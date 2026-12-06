"""AI analysis, reusing the existing FolderX modules in src/.

frame_analyzer, shot_analyzer, asset_analyzer, filename_generator,
search_indexer and semantic_search are imported unchanged. This file only:
  * points them at the chosen Ollama address and models,
  * gives Ollama a bigger context window so long shots aren't cut off,
  * tells the shot analyzer what was said during the shot (A-roll needs speech),
  * skips the AI for work it doesn't need (repeated moments, one-frame shots),
  * embeds in batches so a large library doesn't go out in one huge request.
"""
import base64
import json
import shutil
import subprocess
import tempfile
import threading
import types
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from . import config

import frame_analyzer      # noqa: E402  (from src/)
import shot_analyzer       # noqa: E402
import asset_analyzer      # noqa: E402
import filename_generator  # noqa: E402
import search_indexer      # noqa: E402
import semantic_search     # noqa: E402

REUSED_MODULES = (frame_analyzer, shot_analyzer, asset_analyzer, filename_generator,
                  search_indexer, semantic_search)
_context = threading.local()
_settings = {"ollama_url": "http://localhost:11434", "num_ctx": 8192, "frames_per_call": 4,
             "vision_parallel": 1, "vision_model": "qwen2.5vl:7b", "reasoning_model": "qwen2.5:14b",
             "panel_width": 640}


def _request(url, data=None, headers=None, method=None):
    base = _settings["ollama_url"].rstrip("/")
    for default in ("http://localhost:11434", "http://127.0.0.1:11434"):
        if url.startswith(default):
            url = base + url[len(default):]
    if data and url.endswith("/api/generate"):
        payload = json.loads(data.decode("utf-8"))
        payload.setdefault("options", {}).setdefault("num_ctx", int(_settings["num_ctx"]))
        payload.setdefault("keep_alive", "30m")
        data = json.dumps(payload).encode("utf-8")
    return urllib.request.Request(url, data=data, headers=headers or {}, method=method)


_SHIM = types.SimpleNamespace(
    request=types.SimpleNamespace(Request=_request, urlopen=urllib.request.urlopen),
    error=urllib.error,
)
_original_shot_call = shot_analyzer.call_ollama
_failures = {}


def _quiet(*args, **kwargs):
    pass


def _shot_call_with_speech(frame_observations):
    speech = getattr(_context, "speech", None)
    extra = {"speech_heard_during_shot": speech if speech else (
        "none detected" if speech == "" else "unknown (speech was not transcribed)")}
    return _original_shot_call(list(frame_observations) + [extra])


def configure(settings):
    _settings["ollama_url"] = settings.get("ollama_url") or "http://localhost:11434"
    _settings["num_ctx"] = int(settings.get("num_ctx") or 8192)
    _settings["frames_per_call"] = max(1, min(6, int(settings.get("frames_per_call") or 4)))
    _settings["vision_parallel"] = max(1, min(4, int(settings.get("vision_parallel") or 1)))
    _settings["vision_model"] = settings["vision_model"]
    _settings["reasoning_model"] = settings["reasoning_model"]
    _settings["panel_width"] = int(settings.get("panel_width") or 640)
    for module in REUSED_MODULES:
        module.urllib = _SHIM
        module.print = _quiet      # their progress printouts would flood the app log
    frame_analyzer.MODEL = settings["vision_model"]
    shot_analyzer.MODEL = settings["reasoning_model"]
    asset_analyzer.MODEL = settings["reasoning_model"]
    filename_generator.MODEL = settings["reasoning_model"]
    search_indexer.MODEL = settings["embed_model"]
    semantic_search.MODEL = settings["embed_model"]
    shot_analyzer.call_ollama = _shot_call_with_speech


LAST_STATS = threading.local()


def ollama_json(model, prompt, timeout=300, temperature=0.1, images=None, max_tokens=None):
    """Call Ollama for a JSON answer. Timing details go to LAST_STATS.stats."""
    options = {"temperature": temperature}
    if max_tokens:
        options["num_predict"] = int(max_tokens)
    payload = {"model": model, "prompt": prompt, "stream": False, "format": "json", "options": options}
    if images:
        payload["images"] = images
    req = _request("http://localhost:11434/api/generate", json.dumps(payload).encode("utf-8"),
                   {"Content-Type": "application/json"}, "POST")
    with urllib.request.urlopen(req, timeout=timeout) as response:
        result = json.loads(response.read().decode("utf-8"))
    LAST_STATS.stats = {
        "prompt_tokens": result.get("prompt_eval_count"), "output_tokens": result.get("eval_count"),
        "prompt_seconds": round((result.get("prompt_eval_duration") or 0) / 1e9, 2),
        "output_seconds": round((result.get("eval_duration") or 0) / 1e9, 2),
        "load_seconds": round((result.get("load_duration") or 0) / 1e9, 2),
        "total_seconds": round((result.get("total_duration") or 0) / 1e9, 2),
    }
    return json.loads(result["response"])


def ollama_models(settings, timeout=5):
    url = (settings.get("ollama_url") or "http://localhost:11434").rstrip("/") + "/api/tags"
    with urllib.request.urlopen(url, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    return sorted(m.get("name") for m in data.get("models", []) if m.get("name"))


# --------------------------------------------------------------------- frames

_COPY_FIELDS = ("ai_description", "ai_people", "ai_actions", "ai_environment",
                "ai_camera_shot_type", "ai_tags", "ai_analysis_json", "ai_model")


GRID_PROMPT = """You are looking at {n} frames from one video clip, placed in a grid and numbered
left to right, top to bottom (1 to {n}). Describe each frame for a video editor's footage library.

Return JSON only:
{{"frames": [{{"frame": 1,
  "description": "one sentence, at most 25 words",
  "people": ["position: short visible description"],
  "actions": ["short visible action"],
  "environment": "a few words",
  "camera_shot_type": "extreme close-up, close-up, medium, wide or extreme wide, plus angle if clear",
  "tags": ["up to 6 short search tags"]}}]}}

Rules:
- Exactly {n} items, in frame order.
- Only what is visible. Do not guess identities, brands, exact breeds, emotions or professions.
- Use empty lists when there are no people or no clear actions.
- English only. Keep every field short."""

SINGLE_PROMPT = GRID_PROMPT.replace(
    "You are looking at {n} frames from one video clip, placed in a grid and numbered\nleft to right, top to bottom (1 to {n}).",
    "You are looking at one frame from a video clip (frame 1, n={n}).")
assert SINGLE_PROMPT != GRID_PROMPT


def _encode(path):
    return base64.b64encode(Path(path).read_bytes()).decode("ascii")


def make_grid(paths, out_path, panel_width=640):
    """Tile frames into one image (2 columns for up to 4 frames, 3 columns for 5-6)."""
    n = len(paths)
    cols = 2 if n <= 4 else 3
    if n == 1:
        cols = 1
    panel_h = int(round(panel_width * 9 / 16 / 2) * 2)
    gap = 8
    cell_w, cell_h = panel_width + gap, panel_h + gap
    filters, labels, layout = [], [], []
    for i in range(n):
        filters.append(f"[{i}:v]scale={panel_width}:{panel_h}:force_original_aspect_ratio=decrease,"
                       f"pad={cell_w}:{cell_h}:(ow-iw)/2:(oh-ih)/2:color=white[p{i}]")
        labels.append(f"[p{i}]")
        layout.append(f"{(i % cols) * cell_w}_{(i // cols) * cell_h}")
    if n == 1:
        graph = filters[0].replace("[p0]", "")
        cmd = [config.ffmpeg_bin(), "-v", "error", "-y", "-i", str(paths[0]), "-vf",
               graph.replace("[0:v]", ""), "-frames:v", "1", "-q:v", "3", str(out_path)]
    else:
        graph = ";".join(filters) + ";" + "".join(labels) + \
            f"xstack=inputs={n}:layout={'|'.join(layout)}:fill=white"
        cmd = [config.ffmpeg_bin(), "-v", "error", "-y"]
        for path in paths:
            cmd += ["-i", str(path)]
        cmd += ["-filter_complex", graph, "-frames:v", "1", "-q:v", "3", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, timeout=120)
    if result.returncode != 0 or not Path(out_path).is_file():
        raise RuntimeError("could not build frame grid: " + result.stderr.decode("utf-8", "replace")[-200:])


def _to_old_format(item):
    """Grid answers -> the same fields frame_analyzer saves, so everything downstream works."""
    def as_list(value):
        return value if isinstance(value, list) else ([value] if value else [])
    people = []
    for person in as_list(item.get("people")):
        if isinstance(person, dict):
            people.append({"position": str(person.get("position", "")), "description": str(person.get("description", ""))})
        else:
            position, _, text = str(person).partition(":")
            people.append({"position": position.strip() if text else "", "description": (text or position).strip()})
    actions = []
    for action in as_list(item.get("actions")):
        if isinstance(action, dict):
            actions.append({"subject": str(action.get("subject", "")), "description": str(action.get("description", ""))})
        else:
            actions.append({"subject": "", "description": str(action).strip()})
    tags = [str(t).strip() for t in as_list(item.get("tags")) if str(t).strip()][:8]
    return {
        "description": str(item.get("description") or "").strip(),
        "people": people, "actions": actions,
        "environment": str(item.get("environment") or "").strip(),
        "camera_shot_type": str(item.get("camera_shot_type") or "").strip(),
        "tags": tags,
    }


def describe_batch(paths, model=None, panel_width=None, grid_path=None):
    """Describe 1-6 frames with ONE vision call. Returns a list of analyses (old format)."""
    model = model or _settings["vision_model"]
    n = len(paths)
    panel_width = panel_width or _settings["panel_width"]
    tmp_dir = Path(tempfile.mkdtemp(prefix="fx_grid_"))
    try:
        image = Path(grid_path) if grid_path else tmp_dir / "grid.jpg"
        make_grid(paths, image, panel_width if n > 1 else max(panel_width, 768))
        prompt = (GRID_PROMPT if n > 1 else SINGLE_PROMPT).format(n=n)
        answer = ollama_json(model, prompt, images=[_encode(image)], max_tokens=110 * n + 80)
    finally:
        if not grid_path:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    frames = answer.get("frames") if isinstance(answer, dict) else None
    if isinstance(answer, list):
        frames = answer
    if not isinstance(frames, list) or len(frames) != n:
        raise ValueError(f"expected {n} frame answers, got {len(frames) if isinstance(frames, list) else 'none'}")
    results = [_to_old_format(item if isinstance(item, dict) else {}) for item in frames]
    if any(not r["description"] for r in results):
        raise ValueError("empty description in answer")
    return results


def _save_frame(conn, frame_id, analysis, model_label):
    conn.execute(
        """UPDATE frame_analyses SET ai_description=?, ai_people=?, ai_actions=?, ai_environment=?,
           ai_camera_shot_type=?, ai_tags=?, ai_analysis_json=?, ai_model=?, ai_analysis_status='completed'
           WHERE id=?""",
        (analysis["description"], json.dumps(analysis["people"], ensure_ascii=False),
         json.dumps(analysis["actions"], ensure_ascii=False), analysis["environment"],
         analysis["camera_shot_type"], json.dumps(analysis["tags"], ensure_ascii=False),
         json.dumps(analysis, ensure_ascii=False), model_label, frame_id))


def describe_frames(conn, asset_id, cancelled=lambda: False, progress=None, log=print):
    rows = conn.execute(
        """SELECT f.id, f.timestamp_seconds, f.thumbnail_path, f.reused_from, f.ai_analysis_status
           FROM frame_analyses f JOIN shots s ON s.id = f.shot_id
           WHERE s.asset_id = ? ORDER BY f.timestamp_seconds""", (asset_id,)).fetchall()
    todo = [r for r in rows if r["ai_analysis_status"] != "completed"]
    direct = [r for r in todo if not r["reused_from"] and r["thumbnail_path"]]
    reused = [r for r in todo if r["reused_from"]]
    size = _settings["frames_per_call"]
    batches = [direct[i:i + size] for i in range(0, len(direct), size)]
    model = _settings["vision_model"]
    done = [0]

    def run(batch):
        return describe_batch([r["thumbnail_path"] for r in batch], model)

    def fallback(batch):
        # The grid answer was unusable: split the batch in half and try again
        # (6 -> 3 + 3 -> 1 + 2 ...) instead of falling straight to one-by-one.
        if cancelled() or not batch:
            return
        if len(batch) == 1:
            row = batch[0]
            try:
                analysis = describe_batch([row["thumbnail_path"]], model)[0]
                _save_frame(conn, row["id"], analysis, model)
            except Exception:
                conn.execute("UPDATE frame_analyses SET ai_analysis_status='failed' WHERE id=?", (row["id"],))
            conn.commit()
            return
        middle = len(batch) // 2
        for half in (batch[:middle], batch[middle:]):
            try:
                store(half, run(half))
            except Exception:
                fallback(half)

    def note_failure(size):
        # If big grids keep failing with this model, use smaller ones for the rest of the run.
        _failures[size] = _failures.get(size, 0) + 1
        if _failures[size] >= 3 and _settings["frames_per_call"] == size and size > 2:
            _settings["frames_per_call"] = size - 2
            log(f"  {size} frames per call keeps failing with this model; using {size - 2} from now on")

    def store(batch, results):
        for row, analysis in zip(batch, results):
            _save_frame(conn, row["id"], analysis, f"{model} (x{len(batch)})" if len(batch) > 1 else model)
        conn.commit()

    workers = _settings["vision_parallel"]
    if workers > 1 and len(batches) > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}
            queue_ = list(batches)
            while (queue_ or pending) and not cancelled():
                while queue_ and len(pending) < workers:
                    batch = queue_.pop(0)
                    pending[pool.submit(run, batch)] = batch
                finished, _ = wait(list(pending), return_when=FIRST_COMPLETED)
                for future in finished:
                    batch = pending.pop(future)
                    try:
                        store(batch, future.result())
                    except Exception as error:
                        log(f"  grid answer unusable ({str(error)[:80]}); retrying in smaller groups")
                        note_failure(len(batch))
                        fallback(batch)
                    done[0] += len(batch)
                    if progress:
                        progress(done[0], len(direct))
            if cancelled():
                return False
    else:
        for batch in batches:
            if cancelled():
                return False
            try:
                store(batch, run(batch))
            except Exception as error:
                log(f"  grid answer unusable ({str(error)[:80]}); retrying in smaller groups")
                note_failure(len(batch))
                fallback(batch)
            done[0] += len(batch)
            if progress:
                progress(done[0], len(direct))
    for row in reused:
        source = conn.execute(
            f"SELECT {', '.join(_COPY_FIELDS)}, ai_analysis_status FROM frame_analyses WHERE id = ?",
            (row["reused_from"],)).fetchone()
        if source and source["ai_analysis_status"] == "completed":
            conn.execute(
                f"UPDATE frame_analyses SET {', '.join(f + ' = ?' for f in _COPY_FIELDS)}, "
                "ai_analysis_status = 'completed' WHERE id = ?",
                tuple(source[f] for f in _COPY_FIELDS) + (row["id"],))
        elif row["thumbnail_path"] and not cancelled():
            fallback([row])
    conn.commit()
    failed = conn.execute(
        """SELECT COUNT(*) FROM frame_analyses f JOIN shots s ON s.id = f.shot_id
           WHERE s.asset_id = ? AND f.ai_analysis_status = 'failed'""", (asset_id,)).fetchone()[0]
    if failed:
        log(f"  {failed} frame(s) could not be described")
    return True


# --------------------------------------------------------------------- shots

def _speech_during(conn, asset_id, start, end, known):
    if not known:
        return None
    rows = conn.execute(
        """SELECT text FROM transcripts WHERE asset_id = ? AND end_seconds > ? AND start_seconds < ?
           ORDER BY start_seconds""", (asset_id, start, end)).fetchall()
    text = " ".join(r["text"] for r in rows).strip()
    return text[:600]


def _derive_shot(conn, shot, frames, speech):
    """Shot summary built from its frame answers, without another AI call.
    A-Roll needs people on screen and speech during the shot."""
    descriptions, subjects, actions, tags, cameras = [], [], [], [], []
    has_people = False
    for frame in frames:
        text = (frame["ai_description"] or "").strip()
        if text and text not in descriptions:
            descriptions.append(text)
        for person in json.loads(frame["ai_people"] or "[]"):
            has_people = True
            label = person.get("description", "") if isinstance(person, dict) else str(person)
            if label and label not in subjects:
                subjects.append(label)
        for action in json.loads(frame["ai_actions"] or "[]"):
            label = action.get("description", "") if isinstance(action, dict) else str(action)
            if label:
                existing = next((a for a in actions if a["description"] == label), None)
                if existing:
                    existing["observed_at"].append(frame["timestamp_seconds"])
                else:
                    actions.append({"description": label, "observed_at": [frame["timestamp_seconds"]]})
        for tag in json.loads(frame["ai_tags"] or "[]"):
            if tag not in tags:
                tags.append(tag)
        if frame["ai_camera_shot_type"]:
            cameras.append(frame["ai_camera_shot_type"])
    talking = bool(speech) and len(speech.split()) >= 4
    if has_people and talking:
        classification, confidence = "A-Roll", 0.65
    elif has_people:
        classification, confidence = "B-Roll", 0.6
    else:
        classification, confidence = "B-Roll", 0.75
    camera = max(set(cameras), key=cameras.count) if cameras else None
    description = " Then: ".join(descriptions[:3])
    analysis = {
        "description": description, "classification": classification,
        "classification_confidence": confidence, "subjects": subjects[:8], "actions": actions[:10],
        "camera_shot": camera, "camera_angle": None, "tags": tags[:15],
        "derived_from_frames": [f["id"] for f in frames],
        "rule": "people + speech => A-Roll, otherwise B-Roll",
    }
    conn.execute(
        """UPDATE shots SET description=?, classification=?, classification_confidence=?, subjects=?,
           actions=?, camera_shot=?, camera_angle=NULL, ai_analysis_json=?, ai_model='rule',
           ai_analysis_status='completed', analysis_status='analyzed' WHERE id=?""",
        (description, classification, confidence, json.dumps(subjects[:8], ensure_ascii=False),
         json.dumps(actions[:10], ensure_ascii=False), camera, json.dumps(analysis, ensure_ascii=False), shot["id"]))
    conn.commit()


def analyze_shots(conn, asset, speech_known, cancelled=lambda: False, progress=None, use_ai=False):
    """use_ai=False (default): summarize shots from frame answers, no AI calls.
    use_ai=True: the older, slower per-shot reasoning call (shot_analyzer.py)."""
    shots = conn.execute(
        """SELECT * FROM shots WHERE asset_id = ? AND (ai_analysis_status IS NULL
           OR ai_analysis_status IN ('pending', 'failed')) ORDER BY start_seconds""",
        (asset["id"],)).fetchall()
    for index, shot in enumerate(shots, 1):
        if cancelled():
            return False
        frames = conn.execute(
            """SELECT * FROM frame_analyses WHERE shot_id = ? AND ai_analysis_status = 'completed'
               ORDER BY timestamp_seconds""", (shot["id"],)).fetchall()
        speech = _speech_during(conn, asset["id"], shot["start_seconds"], shot["end_seconds"], speech_known)
        if frames and (not use_ai or len(frames) == 1):
            _derive_shot(conn, shot, frames, speech)
        elif frames:
            _context.speech = speech
            try:
                shot_analyzer.analyze_shot(conn, shot["id"])
            finally:
                _context.speech = None
        if progress:
            progress(index, len(shots))
    return True


# --------------------------------------------------------------------- asset

CLIP_PROMPT = """You are organizing raw video footage for a professional video editor.
Below is what was seen in one clip (moments with times), how much of it has speech, and a
transcript excerpt. Using ONLY this evidence, summarize the clip, decide where it belongs, and name it.

Return JSON only:
{
  "description": "1-2 short sentences about the whole clip",
  "main_subjects": ["at most 4"],
  "main_activities": ["at most 4"],
  "environments": ["at most 2"],
  "content_categories": ["at most 2"],
  "search_tags": ["at most 8 tags"],
  "content_type": "A-Roll | B-Roll | Mixed | Screen-Recording | Graphics | Undefined",
  "talk_topic": "what the speech is about in 2-4 words, or empty if there is no meaningful speech",
  "topic": "2-3 word Title Case folder label (see rules)",
  "environment": "Indoor | Outdoor | Mixed | Unknown",
  "confidence": 0.0,
  "reason": "a few words",
  "filename": "Environment_MainSubject-MainActivity"
}

Rules:
- A-Roll: someone ON SCREEN speaking to camera, an interview, podcast or conversation where the speech matters.
  It needs speech. If speech_ratio is below 0.1, it is NOT A-Roll.
- Speech from people who are not visible (crew directions, off-camera chatter like "go go go", "recording
  now") does NOT make a clip A-Roll or Mixed. Use the "people" counts in the moments to judge this.
- B-Roll: supporting visuals. Mixed: substantial A-Roll and B-Roll parts. Screen-Recording: a captured screen.
  Graphics: titles, animation, slides. Undefined: evidence too weak.
- talk_topic: read the transcript and say what the person is talking ABOUT (e.g. "Niche Marketing",
  "Agency Growth", "Product Review", "Wedding Vows"). Empty for B-Roll or crew chatter.
- topic for A-Roll and Mixed: the talk_topic, made general enough that clips about the same subject share
  it (e.g. "Marketing Advice", "Agency Growth"). Never just "Interview", "Talking" or "Speech".
- topic for B-Roll and the rest: the main subject or setting SEEN, general enough that similar clips share it
  (e.g. "Dental Clinic", "Office Work", "Dog", "City Night"). No camera terms, no words like footage or video.
- filename for B-Roll and the rest: describe what is SEEN (place, subject, action), not what is said.
- filename: name concrete people, objects, actions and places. Never vague words like Scene, Shot, Footage,
  Stuff, Productivity, Lifestyle, Moment or Vibe ("Laptop-Notebook-Desk" not "Productivity-Scene").
- filename for A-Roll and Mixed: who and where, then what is talked about,
  e.g. "Man-At-Table_Niche-Marketing-Mistakes" or "Woman-Office_Hiring-Tips".
- filename format: English words joined with hyphens, sections joined with underscores, under 60 characters,
  no extension, no numbering, no generic words like Video, Footage or Clip.
- Only details supported by the evidence. Lower the confidence when unsure.

EVIDENCE:
"""

MAX_MOMENTS_IN_PROMPT = 40
SUMMARY_VERSION = 4      # raise when CLIP_PROMPT changes; unorganized clips get a fresh summary


TRANSCRIPT_CHARS = 1600


def _transcript_sample(conn, asset_id, limit=TRANSCRIPT_CHARS):
    """The whole transcript if it is short, otherwise pieces spread over the beginning, middle and end,
    so the topic comes from the full talk and not just its first minute."""
    texts = [(r["text"] or "").strip() for r in conn.execute(
        "SELECT text FROM transcripts WHERE asset_id = ? ORDER BY start_seconds", (asset_id,))]
    texts = [t for t in texts if t]
    full = " ".join(texts)
    if len(full) <= limit:
        return full
    average = max(1, len(full) // len(texts))
    count = max(3, limit // (average + 5))
    step = len(texts) / count
    picked = [texts[int(i * step)] for i in range(count)]
    return " ... ".join(picked)[:limit]


def _clip_evidence(conn, asset):
    rows = conn.execute(
        """SELECT f.moment_start, f.moment_end, f.timestamp_seconds, f.ai_description, f.ai_people,
                  f.ai_actions, f.ai_camera_shot_type, f.reused_from, s.classification
           FROM frame_analyses f JOIN shots s ON s.id = f.shot_id
           WHERE s.asset_id = ? AND f.ai_analysis_status = 'completed' ORDER BY f.timestamp_seconds""",
        (asset["id"],)).fetchall()
    moments, last = [], None
    for row in rows:
        if row["ai_description"] == last:
            continue
        last = row["ai_description"]
        start = row["moment_start"] if row["moment_start"] is not None else row["timestamp_seconds"]
        end = row["moment_end"] if row["moment_end"] is not None else row["timestamp_seconds"]
        moments.append({"time": f"{start:.0f}-{end:.0f}s", "seen": (row["ai_description"] or "")[:220],
                        "people": len(json.loads(row["ai_people"] or "[]")),
                        "camera": row["ai_camera_shot_type"], "shot_guess": row["classification"]})
    if len(moments) > MAX_MOMENTS_IN_PROMPT:
        step = len(moments) / MAX_MOMENTS_IN_PROMPT
        moments = [moments[int(i * step)] for i in range(MAX_MOMENTS_IN_PROMPT)]
    transcript = _transcript_sample(conn, asset["id"])
    return {
        "duration_seconds": round(asset["duration_seconds"] or 0, 1),
        "has_audio": bool(asset["has_audio"]),
        "speech_ratio": asset["speech_ratio"] if asset["speech_ratio"] is not None else "unknown",
        "moments": moments,
        "transcript_excerpt": transcript,
    }


def summarize_clip(conn, asset, model=None):
    """ONE reasoning call per clip: overall analysis (same fields asset_analyzer saves),
    content type + topic for the folder, and a filename."""
    model = model or _settings["reasoning_model"]
    evidence = _clip_evidence(conn, asset)
    if not evidence["moments"]:
        raise ValueError("no described frames")
    answer = ollama_json(model, CLIP_PROMPT + json.dumps(evidence, ensure_ascii=False), max_tokens=450)
    if not isinstance(answer, dict) or not str(answer.get("description") or "").strip():
        raise ValueError("clip summary missing a description")

    def as_list(key):
        value = answer.get(key)
        return [str(v) for v in value] if isinstance(value, list) else ([str(value)] if value else [])

    content_type = str(answer.get("content_type") or "Undefined").strip()
    if content_type not in ("A-Roll", "B-Roll", "Mixed", "Screen-Recording", "Graphics", "Undefined"):
        content_type = "Undefined"
    try:
        confidence = max(0.0, min(1.0, float(answer.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0.0
    ratio = asset["speech_ratio"]
    if content_type == "A-Roll" and ratio is not None and ratio < 0.1:
        content_type, confidence = "B-Roll", min(confidence, 0.6)
    if ratio is None and content_type in ("A-Roll", "Mixed"):
        confidence = min(confidence, 0.6)
    overall = {
        "description": str(answer["description"]).strip(),
        "main_subjects": as_list("main_subjects"), "main_activities": as_list("main_activities"),
        "environments": as_list("environments"), "content_categories": as_list("content_categories"),
        "search_tags": as_list("search_tags")[:15],
        "overall_content_type": content_type if content_type in ("A-Roll", "B-Roll", "Mixed") else "Undefined",
    }
    metadata = json.loads(asset["ai_metadata"] or "{}")
    shot_ids = [r["id"] for r in conn.execute("SELECT id FROM shots WHERE asset_id = ? ORDER BY start_seconds",
                                              (asset["id"],))]
    metadata.update({
        "asset_id": asset["id"], "model": model, "overall_analysis": overall, "shot_ids": shot_ids,
        "folderx_classification": {
            "content_type": content_type, "topic": str(answer.get("topic") or "").strip(),
            "talk_topic": str(answer.get("talk_topic") or "").strip()[:60],
            "environment": str(answer.get("environment") or "Unknown").strip(),
            "confidence": round(confidence, 2), "reason": str(answer.get("reason") or "")[:200],
            "source": "clip_summary", "model": model,
        },
        "folderx_name": str(answer.get("filename") or "").strip()[:80],
        "folderx_summary_version": SUMMARY_VERSION,
    })
    conn.execute(
        """UPDATE assets SET ai_description = ?, ai_metadata = ?, scan_status = 'analyzed',
           updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
        (overall["description"], json.dumps(metadata, ensure_ascii=False), asset["id"]))
    conn.commit()
    return True


MAX_SHOTS_IN_PROMPT = 40


def analyze_asset(conn, asset_id):
    """asset_analyzer.analyze_asset with long videos condensed so the prompt fits."""
    count = conn.execute(
        "SELECT COUNT(*) FROM shots WHERE asset_id = ? AND ai_analysis_status = 'completed'",
        (asset_id,)).fetchone()[0]
    if count <= MAX_SHOTS_IN_PROMPT:
        return asset_analyzer.analyze_asset(conn, asset_id)
    original = asset_analyzer.call_ollama

    def condensed(shots):
        step = len(shots) / MAX_SHOTS_IN_PROMPT
        picked = [dict(shots[int(i * step)]) for i in range(MAX_SHOTS_IN_PROMPT)]
        for shot in picked:
            shot["description"] = (shot.get("description") or "")[:300]
        return original(picked)

    asset_analyzer.call_ollama = condensed
    try:
        return asset_analyzer.analyze_asset(conn, asset_id)
    finally:
        asset_analyzer.call_ollama = original


def summarize_audio_asset(conn, asset):
    rows = conn.execute("SELECT text FROM transcripts WHERE asset_id = ? ORDER BY start_seconds",
                        (asset["id"],)).fetchall()
    text = " ".join(r["text"] for r in rows).strip()
    description = ("Audio recording. Speech: " + text[:400]) if text else "Audio recording with no detected speech."
    metadata = json.loads(asset["ai_metadata"] or "{}")
    metadata["overall_analysis"] = {
        "description": description, "main_subjects": [], "main_activities": [], "environments": [],
        "content_categories": ["Audio"], "search_tags": ["audio"], "overall_content_type": "Undefined"}
    conn.execute("UPDATE assets SET ai_description=?, ai_metadata=?, scan_status='analyzed' WHERE id=?",
                 (description, json.dumps(metadata, ensure_ascii=False), asset["id"]))
    conn.commit()


# --------------------------------------------------------------------- search index

BATCH = 48


def index_frames(conn, cancelled=lambda: False, progress=None):
    """search_indexer.run_indexer, but in batches (one request per 48 frames)."""
    search_indexer.create_search_table(conn)
    pending = []
    for frame in search_indexer.get_frames(conn):
        frame = dict(frame)
        text = search_indexer.build_frame_text(frame)
        if not text:
            continue
        existing = search_indexer.get_existing_index(conn, frame["frame_id"])
        if existing and existing["search_text"] == text and existing["model_name"] == search_indexer.MODEL:
            continue
        pending.append((frame, text))
    for start in range(0, len(pending), BATCH):
        if cancelled():
            return False
        batch = pending[start:start + BATCH]
        vectors = search_indexer.generate_embeddings([text for _, text in batch])
        for (frame, text), vector in zip(batch, vectors):
            search_indexer.save_embedding(conn, frame, text, vector)
        conn.commit()
        if progress:
            progress(min(len(pending), start + BATCH), len(pending))
    return True


def _transcript_chunks(rows, target=25.0):
    chunk, chunks = [], []
    for row in rows:
        chunk.append(row)
        if row["end_seconds"] - chunk[0]["start_seconds"] >= target:
            chunks.append(chunk)
            chunk = []
    if chunk:
        chunks.append(chunk)
    return [(c[0]["start_seconds"], c[-1]["end_seconds"], " ".join(r["text"] for r in c)) for c in chunks]


def index_transcripts(conn, asset_ids, cancelled=lambda: False):
    for asset_id in asset_ids:
        if cancelled():
            return False
        conn.execute("DELETE FROM transcript_search_index WHERE asset_id = ?", (asset_id,))
        rows = conn.execute("SELECT * FROM transcripts WHERE asset_id = ? ORDER BY start_seconds",
                            (asset_id,)).fetchall()
        chunks = _transcript_chunks(rows)
        for start in range(0, len(chunks), BATCH):
            batch = chunks[start:start + BATCH]
            vectors = search_indexer.generate_embeddings([c[2] for c in batch])
            for (c_start, c_end, text), vector in zip(batch, vectors):
                vec = np.asarray(vector, dtype=np.float32)
                conn.execute(
                    """INSERT INTO transcript_search_index (asset_id, start_seconds, end_seconds, text,
                       embedding, dimensions, model_name) VALUES (?,?,?,?,?,?,?)""",
                    (asset_id, c_start, c_end, text, vec.tobytes(), len(vec), search_indexer.MODEL))
        conn.commit()
    return True
