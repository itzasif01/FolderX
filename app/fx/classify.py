"""Folder categories and filenames, decided from what is actually in the footage.

Step 1 (per clip): the reasoning model reads the clip's analysis, shot types and
how much speech it has, and returns a content type (A-Roll, B-Roll, ...) and a
short topic label such as "Dental Clinic" or "Dog".
Step 2 (whole library): topic labels that mean the same thing are merged into
shared folders, reusing folders that already exist.
Folder = <content type>/<topic>. Unclear clips go to 99_Review.
Filenames reuse filename_generator.generate_ai_name from src/.
"""
import json
import math
import re

from . import analyze, images

import filename_generator    # noqa: E402  (from src/)

TYPE_DIRS = {
    "A-Roll": "01_A-Roll",
    "B-Roll": "02_B-Roll",
    "Mixed": "03_Mixed",
    "Screen-Recording": "04_Screen-Recordings",
    "Graphics": "05_Graphics",
    "Audio-Only": "06_Audio-Only",
}
REVIEW_DIR = "99_Review"
MIN_CONFIDENCE = 0.5

CLIP_PROMPT = """You are organizing raw video footage for a professional video editor.
Decide what kind of footage this clip is, using ONLY the evidence below.

Return valid JSON only:
{
  "content_type": "A-Roll | B-Roll | Mixed | Screen-Recording | Graphics | Undefined",
  "topic": "2-3 word Title Case label for the main subject or setting",
  "environment": "Indoor | Outdoor | Mixed | Unknown",
  "confidence": 0.0,
  "reason": "one short sentence"
}

Rules:
- A-Roll: a person speaking to camera, an interview, a podcast or a conversation where the speech matters. It needs speech.
- If speech_ratio is below 0.1, it is NOT A-Roll.
- B-Roll: supporting visuals of people, places, objects, animals or activities.
- Mixed: substantial A-Roll and B-Roll parts in the same clip.
- Screen-Recording: a captured computer or phone screen. Graphics: titles, animation, slides.
- Undefined: the evidence is too weak to decide.
- topic: general enough that similar clips share it (e.g. "Dental Clinic", "Office Work", "Dog",
  "Cooking", "City Street", "Product Demo", "Interview"). No camera terms. No words like "footage" or "video".
- Do not invent details that are not in the evidence. Use a lower confidence when unsure.

EVIDENCE:
"""

MERGE_PROMPT = """You are creating a simple folder structure for a video editor's footage library.
Below are topic labels produced for individual clips, with how many clips have each label,
and folders that already exist.

Group the labels into a FEW broad folders that an editor would browse, and map every label to one.
- Merge labels about the same kind of subject or place, even when the time of day, lighting or
  activity differs (e.g. "City Night", "City Dusk", "Cityscape", "Urban Scene", "Pedestrian
  Movement" -> "City").
- Keep clearly different subjects apart (e.g. "City", "Nature", "Interview", "Food", "Dog").
- A folder should usually hold several clips; avoid folders with one clip unless the subject is
  truly different from everything else.
- Prefer existing folder names when they fit, but NEVER put a label into a folder about a
  different subject or place (e.g. "Office Work" must not go into "City Night"); a label that
  fits no folder gets its own folder.
- Short Title Case names of 1-2 words. At most {limit} folders.

Return valid JSON only: {{"mapping": {{"<label>": "<folder name>", ...}}}}
Every label must appear exactly once as a key.

EXISTING FOLDERS: {existing}
LABELS: {labels}
"""


def _words(text):
    """Split on anything that is not a letter/digit, and on CamelCase (WaterTower -> Water Tower)."""
    words = []
    for chunk in re.findall(r"[A-Za-z0-9]+", text or ""):
        words += re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+", chunk)
    return [w[:1].upper() + w[1:] if not w.isupper() or len(w) <= 1 else w for w in words if w]


def _concrete_words(text):
    return [w for w in _words(text) if w.lower() not in images.VAGUE_WORDS]


def normalize_name(text, limit=60):
    """One naming style everywhere: Place_Subject-Action (e.g. City_Dusk-Water-Tower).
    Vague words (Scene, Footage, Shot, Stuff...) are dropped."""
    sections = [s for s in re.split(r"_+", text or "") if _concrete_words(s)]
    if not sections:
        return ""
    if len(sections) == 1:
        words = _concrete_words(sections[0])
        if len(words) == 1:
            return words[0][:limit]
        name = words[0] + "_" + "-".join(words[1:])
    else:
        name = "-".join(_concrete_words(sections[0])) + "_" + "-".join(
            w for s in sections[1:] for w in _concrete_words(s))
    if len(name) > limit:
        name = name[:limit].rsplit("-", 1)[0]
    return name.strip("-_")


def clean_folder_name(text):
    words = _words(text)[:4]
    return "-".join(words)[:40] or "Unsorted"


def _evidence(conn, asset):
    metadata = json.loads(asset["ai_metadata"] or "{}")
    overall = metadata.get("overall_analysis") or {}
    shots = conn.execute(
        """SELECT classification, classification_confidence, end_seconds - start_seconds AS seconds
           FROM shots WHERE asset_id = ? AND ai_analysis_status = 'completed'""",
        (asset["id"],)).fetchall()
    shot_types = {}
    for shot in shots:
        shot_types[shot["classification"]] = round(shot_types.get(shot["classification"], 0) + shot["seconds"], 1)
    transcript = " ".join(r["text"] for r in conn.execute(
        "SELECT text FROM transcripts WHERE asset_id = ? ORDER BY start_seconds LIMIT 40", (asset["id"],)))
    return {
        "duration_seconds": asset["duration_seconds"],
        "has_audio": bool(asset["has_audio"]),
        "speech_ratio": asset["speech_ratio"] if asset["speech_ratio"] is not None else "unknown",
        "description": overall.get("description") or asset["ai_description"],
        "main_subjects": overall.get("main_subjects"),
        "main_activities": overall.get("main_activities"),
        "environments": overall.get("environments"),
        "content_categories": overall.get("content_categories"),
        "search_tags": (overall.get("search_tags") or [])[:20],
        "seconds_per_shot_type": shot_types,
        "transcript_excerpt": transcript[:700],
    }


def classify_clip(conn, asset, reasoning_model):
    if asset["media_kind"] == "audio":
        evidence = _evidence(conn, asset)
        result = {"content_type": "Audio-Only", "environment": "Unknown", "confidence": 0.9,
                  "reason": "no video stream"}
        try:
            topic = analyze.ollama_json(reasoning_model, CLIP_PROMPT + json.dumps(evidence, ensure_ascii=False))
            result["topic"] = topic.get("topic") or "Audio"
        except Exception:
            result["topic"] = "Audio"
        return result
    evidence = _evidence(conn, asset)
    result = analyze.ollama_json(reasoning_model, CLIP_PROMPT + json.dumps(evidence, ensure_ascii=False))
    content_type = str(result.get("content_type", "Undefined")).strip()
    if content_type not in TYPE_DIRS and content_type != "Undefined":
        content_type = "Undefined"
    try:
        confidence = max(0.0, min(1.0, float(result.get("confidence", 0))))
    except (TypeError, ValueError):
        confidence = 0.0
    ratio = asset["speech_ratio"]
    if content_type == "A-Roll" and ratio is not None and ratio < 0.1:
        content_type, confidence = "B-Roll", min(confidence, 0.6)
    if ratio is None and content_type in ("A-Roll", "Mixed"):
        confidence = min(confidence, 0.6)   # speech not checked: be careful
    return {
        "content_type": content_type,
        "topic": str(result.get("topic") or "").strip(),
        "environment": str(result.get("environment") or "Unknown").strip(),
        "confidence": round(confidence, 2),
        "reason": str(result.get("reason") or "")[:200],
    }


GENERIC_WORDS = {"scene", "scenes", "shot", "shots", "footage", "clip", "clips", "video", "roll", "the",
                 "and", "with", "general", "misc", "other", "content", "visual", "visuals", "view"}


def _key_words(text):
    return {w.lower() for w in _words(text) if len(w) >= 3 and w.lower() not in GENERIC_WORDS}


# Broad folder words and words that clearly belong to them.
RELATED_WORDS = {
    "city": "urban street sidewalk downtown skyline cityscape building traffic crosswalk skyscraper",
    "urban": "city street sidewalk downtown skyline cityscape building traffic",
    "nature": "grass grassy hill field forest tree landscape mountain beach river lake ocean flower meadow",
    "interview": "speaking talking conversation podcast talk speech",
    "office": "desk computer keyboard laptop work meeting",
    "people": "person man woman men women people portrait",
    "food": "eating cooking meal kitchen restaurant drink coffee",
}


TALK_WORDS = {"interview", "interviews", "talking", "talk", "speech", "speaking", "speaker", "podcast",
              "conversation", "head", "a-roll"}

OUTDOOR_PLACE_WORDS = {"city", "urban", "street", "streets", "nature", "park", "outdoor", "outdoors", "night",
                       "dusk", "sky", "skyline", "cityscape", "downtown", "sidewalk", "exterior"}


def _fits(folder, clip_text, outdoor=False):
    """A merged folder must share at least one real word with what the clips show, or (for
    outdoor clips) be a broad outdoor place like "City". Stops a small model from filing
    "hand typing at a desk" under "Urban Night Scene"."""
    folder_words = _key_words(folder)
    if not folder_words:
        return True
    if outdoor and folder_words & OUTDOOR_PLACE_WORDS:
        return True
    text = clip_text.lower()
    for word in folder_words:
        for w in [word] + RELATED_WORDS.get(word, "").split():
            if w in text or (w.endswith("s") and w[:-1] in text):
                return True
    return False


def _merge_topics(labels_with_counts, existing_folders, reasoning_model, asset_count, label_text=None):
    labels = sorted(labels_with_counts)
    identity = {label: clean_folder_name(label) for label in labels}
    if len(labels) <= 1:
        return identity
    limit = max(3, int(round(math.sqrt(asset_count) * 1.5)))
    prompt = MERGE_PROMPT.format(
        limit=limit, existing=json.dumps(sorted(existing_folders)),
        labels=json.dumps({label: labels_with_counts[label] for label in labels}, ensure_ascii=False))
    try:
        mapping = analyze.ollama_json(reasoning_model, prompt).get("mapping", {})
    except Exception:
        return identity
    result = {}
    for label in labels:
        target = mapping.get(label)
        folder = clean_folder_name(target) if isinstance(target, str) and target.strip() else identity[label]
        text = (label_text or {}).get(label, "")
        if label_text is not None and not _fits(folder, label + " " + text, outdoor="environment: outdoor" in text.lower()):
            folder = identity[label]     # the suggested folder is about something else
        result[label] = folder
    return result


def _clip_text(asset):
    """Everything the AI said about a clip, as plain text (for the folder sanity check)."""
    metadata = json.loads(asset["ai_metadata"] or "{}")
    info = metadata.get("folderx_classification") or {}
    parts = [asset["ai_description"] or "", json.dumps(metadata.get("overall_analysis") or "", ensure_ascii=False),
             info.get("topic") or "", info.get("talk_topic") or "",
             "environment: " + str(info.get("environment") or ""),
             metadata.get("folderx_name") or ""]
    return " ".join(str(p) for p in parts)


def _library_assets(conn, folders):
    where = "duplicate_of IS NULL AND pipeline_stage IN ('indexed', 'classified', 'named')"
    if folders:
        from . import media
        return media.assets_in_folders(conn, folders, where=where)
    return conn.execute(f"SELECT * FROM assets WHERE {where} ORDER BY id").fetchall()


def classify_library(conn, settings, cancelled=lambda: False, progress=None, log=print, folders=None):
    """folders: only group clips from these footage folders (None = whole library)."""
    model = settings["reasoning_model"]
    assets = _library_assets(conn, folders)
    todo = [a for a in assets if a["pipeline_stage"] == "indexed"]
    for index, asset in enumerate(todo, 1):
        if cancelled():
            return False
        metadata = json.loads(asset["ai_metadata"] or "{}")
        if (metadata.get("folderx_classification") or {}).get("source") in ("clip_summary", "image_summary"):
            if progress:
                progress(index, len(todo))
            continue        # already decided in the one-call clip/image summary
        try:
            result = classify_clip(conn, asset, model)
        except Exception as error:
            log(f"  classification failed for {asset['filename']}: {error}; sending it to review")
            result = {"content_type": "Undefined", "topic": "", "environment": "Unknown",
                      "confidence": 0.0, "reason": f"AI classification failed: {error}"[:200]}
        metadata["folderx_classification"] = result
        conn.execute("UPDATE assets SET ai_metadata = ? WHERE id = ?",
                     (json.dumps(metadata, ensure_ascii=False), asset["id"]))
        conn.commit()
        if progress:
            progress(index, len(todo))

    # Merge topic labels into shared folders (only among the clips of the chosen folders).
    assets = _library_assets(conn, folders)
    # Talking clips (A-Roll/Mixed) are grouped by what is said; everything else by what is seen.
    # The two groups are merged separately so "Business Mistakes" never lands in a generic "Interview".
    groups = {}
    for asset in assets:
        info = json.loads(asset["ai_metadata"] or "{}").get("folderx_classification") or {}
        if info.get("source") == "image_summary":
            continue    # images use fixed category folders, no merging
        group = groups.setdefault("talk" if info.get("content_type") in ("A-Roll", "Mixed") else "visual",
                                  {"labels": {}, "existing": set(), "text": {}, "count": 0})
        group["count"] += 1
        if asset["organized_path"] and info.get("folder"):
            group["existing"].add(info["folder"])
        elif info.get("topic"):
            topic = info["topic"]
            group["labels"][topic] = group["labels"].get(topic, 0) + 1
            group["text"][topic] = group["text"].get(topic, "") + " " + _clip_text(asset)
    mapping = {}
    for name, group in groups.items():
        if not group["labels"]:
            continue
        merged = _merge_topics(group["labels"], group["existing"], model, group["count"], group["text"])
        if name == "talk":
            for label, folder in merged.items():
                if _key_words(folder) <= TALK_WORDS and not _key_words(label) <= TALK_WORDS:
                    merged[label] = clean_folder_name(label)    # keep the subject, not "Interview"
        mapping.update(merged)
    image_groups = images.group_folders(
        [a for a in assets if a["media_kind"] == "image" and not a["organized_path"]])
    for asset in assets:
        metadata = json.loads(asset["ai_metadata"] or "{}")
        info = metadata.get("folderx_classification") or {}
        if asset["organized_path"] and info.get("folder") and asset["folder_category"]:
            continue    # already organized: keep its folder stable
        content_type = info.get("content_type", "Undefined")
        if content_type in ("A-Roll", "Mixed") and asset["media_kind"] != "audio":
            share = people_on_screen(conn, asset["id"])
            if share is not None and share < 0.2:
                # speech but (almost) nobody visible: off-camera talk, the picture is B-Roll
                content_type = "B-Roll"
                info["content_type"] = "B-Roll"
                info["rule"] = f"speech without people on screen ({int(share * 100)}% of frames) -> B-Roll"
        if info.get("source") == "image_summary":
            confident = float(info.get("confidence") or 0) >= MIN_CONFIDENCE
            category = info.get("category_dir") if confident and info.get("category_dir") else REVIEW_DIR
            if confident and asset["id"] in image_groups:
                category += "/" + image_groups[asset["id"]]     # same client / platform, 2+ items
            conn.execute(
                """UPDATE assets SET folder_category = ?, pipeline_stage =
                   CASE WHEN pipeline_stage = 'indexed' THEN 'classified' ELSE pipeline_stage END,
                   updated_at = CURRENT_TIMESTAMP WHERE id = ?""", (category, asset["id"]))
            continue
        topic_folder = mapping.get(info.get("topic"), clean_folder_name(info.get("topic")))
        if content_type in TYPE_DIRS and float(info.get("confidence") or 0) >= MIN_CONFIDENCE and info.get("topic"):
            category = f"{TYPE_DIRS[content_type]}/{topic_folder}"
        else:
            category = REVIEW_DIR
        info["folder"] = topic_folder
        metadata["folderx_classification"] = info
        conn.execute(
            """UPDATE assets SET folder_category = ?, ai_metadata = ?, pipeline_stage =
               CASE WHEN pipeline_stage = 'indexed' THEN 'classified' ELSE pipeline_stage END,
               updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
            (category, json.dumps(metadata, ensure_ascii=False), asset["id"]))
    conn.commit()
    return True


def people_on_screen(conn, asset_id):
    """Share of described frames that show at least one person (None if no frames)."""
    rows = conn.execute(
        """SELECT f.ai_people FROM frame_analyses f JOIN shots s ON s.id = f.shot_id
           WHERE s.asset_id = ? AND f.ai_analysis_status = 'completed'""", (asset_id,)).fetchall()
    if not rows:
        return None
    with_people = sum(1 for r in rows if json.loads(r["ai_people"] or "[]"))
    return with_people / len(rows)


def _shots_for_naming(conn, asset_id):
    shot_data = []
    for shot in conn.execute(
            """SELECT start_seconds, end_seconds, classification, description, subjects, actions,
               ai_analysis_json FROM shots WHERE asset_id = ? ORDER BY start_seconds LIMIT 30""", (asset_id,)):
        shot_data.append({
            "start_seconds": shot["start_seconds"], "end_seconds": shot["end_seconds"],
            "classification": shot["classification"], "description": (shot["description"] or "")[:300],
            "subjects": shot["subjects"], "actions": shot["actions"],
        })
    return shot_data


def name_library(conn, cancelled=lambda: False, progress=None, log=print):
    """Give every classified clip a descriptive filename, unique inside its folder."""
    assets = conn.execute(
        """SELECT * FROM assets WHERE duplicate_of IS NULL AND pipeline_stage IN ('classified', 'named')
           ORDER BY id""").fetchall()
    used = {}
    for asset in assets:
        if asset["organized_path"] and asset["new_filename"] and asset["folder_category"]:
            used.setdefault(asset["folder_category"].lower(), set()).add(asset["new_filename"].lower())
    # Clips not organized yet are (re)named every run, so names follow the current folders and style.
    todo = [a for a in assets if not a["organized_path"]]
    for index, asset in enumerate(todo, 1):
        if cancelled():
            return False
        extension = (asset["filename"].rsplit(".", 1)[-1].lower() if "." in asset["filename"] else "mp4")
        try:
            if asset["media_kind"] == "image":
                base = images.build_name(json.loads(asset["ai_metadata"] or "{}"), asset["width"], asset["height"])
            elif asset["media_kind"] == "audio":
                info = json.loads(asset["ai_metadata"] or "{}").get("folderx_classification") or {}
                base = "Audio_" + clean_folder_name(info.get("topic") or "Recording")
            elif json.loads(asset["ai_metadata"] or "{}").get("folderx_name"):
                base = json.loads(asset["ai_metadata"])["folderx_name"]
            elif asset["new_filename"]:
                base = asset["new_filename"].rsplit(".", 1)[0].rsplit("_", 1)[0]   # keep earlier AI name
            else:
                base = filename_generator.generate_ai_name(asset, _shots_for_naming(conn, asset["id"]))
            if asset["media_kind"] != "image":
                base = normalize_name(filename_generator.clean_name(base)) or "Clip"
                if asset["media_kind"] == "video" and asset["width"] and asset["height"] and \
                        asset["height"] > asset["width"] * 1.1:
                    base += "_Vertical"      # phone footage for Shorts / Reels
        except Exception as error:
            log(f"  naming failed for {asset['filename']}: {error}")
            base = filename_generator.clean_name(asset["filename"].rsplit(".", 1)[0])[:65] or "Clip"
        folder_key = (asset["folder_category"] or REVIEW_DIR).lower()
        taken = used.setdefault(folder_key, set())
        number = 1
        while f"{base}_{number:03d}.{extension}".lower() in taken:
            number += 1
        new_name = f"{base}_{number:03d}.{extension}"
        taken.add(new_name.lower())
        conn.execute(
            "UPDATE assets SET new_filename = ?, pipeline_stage = 'named', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_name, asset["id"]))
        conn.commit()
        if progress:
            progress(index, len(todo))
    return True
