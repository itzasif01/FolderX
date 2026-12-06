"""Runs the whole analysis: scan -> sample -> speech -> describe -> analyze ->
index -> classify -> name. Resumable: every step is saved per clip, so stopping
and starting again continues where it left off. Organizing is separate and only
runs when the user asks for it.

Sampling (FFmpeg) runs in background threads while the vision model describes
frames of clips that are already sampled, so the CPU and GPU work at the same time.
"""
import json
import os
import queue
import threading
import time
import traceback
from collections import deque

from . import analyze, classify, config, db, images, media, sampler, search, organize
from .transcribe import Transcriber, save_transcript

STEP_WEIGHTS = [("scan", 0.03), ("sample", 0.16), ("speech", 0.11), ("describe", 0.37),
                ("images", 0.06), ("analyze", 0.14), ("index", 0.05), ("classify", 0.08)]


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.thread = None
        self.procs = []
        self.reset("idle")

    def reset(self, state):
        with self.lock:
            self.state = state
            self.kind = None
            self.message = ""
            self.current = ""
            self.started = None
            self.finished = None
            self.steps = {name: [0, 0] for name, _ in STEP_WEIGHTS}
            self.log_lines = deque(maxlen=300)
            self.result = None
            self.error = None
            self.describe_times = deque(maxlen=60)

    # ---------------------------------------------------------------- status

    def log(self, text):
        line = time.strftime("%H:%M:%S ") + str(text)
        with self.lock:
            self.log_lines.append(line)
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass

    def set_step(self, name, done=None, total=None):
        with self.lock:
            if done is not None:
                self.steps[name][0] = done
            if total is not None:
                self.steps[name][1] = total

    def say(self, message, current=None):
        with self.lock:
            self.message = message
            if current is not None:
                self.current = current

    def status(self):
        with self.lock:
            percent = 0.0
            for name, weight in STEP_WEIGHTS:
                done, total = self.steps[name]
                fraction = (done / total) if total else (1.0 if self.state == "finished" else 0.0)
                percent += weight * min(1.0, fraction)
            eta = None
            done, total = self.steps["describe"]
            if len(self.describe_times) >= 3 and total > done:
                per_frame = (self.describe_times[-1] - self.describe_times[0]) / (len(self.describe_times) - 1)
                eta = round(per_frame * (total - done))
            return {
                "state": self.state, "kind": self.kind, "message": self.message, "current": self.current,
                "percent": round(100 * percent, 1) if self.kind == "analyze" else None,
                "steps": {k: {"done": v[0], "total": v[1]} for k, v in self.steps.items()},
                "eta_seconds": eta, "started": self.started, "finished": self.finished,
                "log": list(self.log_lines)[-80:], "result": self.result, "error": self.error,
            }

    def cancelled(self):
        return self.cancel_event.is_set()

    def stop(self):
        self.cancel_event.set()
        speech = getattr(self, "transcriber", None)
        if speech:
            speech.stop()                 # don't wait for a stuck speech helper
        for proc in list(self.procs):
            try:
                proc.kill()
            except OSError:
                pass

    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, kind, target, *args):
        if self.busy():
            raise RuntimeError("FolderX is already working. Stop it first or wait.")
        self.reset("running")
        self.kind = kind
        self.started = time.time()
        self.cancel_event.clear()

        def runner():
            try:
                self.result = target(self, *args)
                self.state = "stopped" if self.cancelled() else "finished"
            except sampler.Cancelled:
                self.state = "stopped"
            except Exception as error:
                self.error = str(error)
                self.state = "failed"
                self.log("ERROR: " + str(error))
                self.log(traceback.format_exc(limit=4))
            finally:
                self.finished = time.time()
                self.say({"finished": "Done.", "stopped": "Stopped. Start again to continue where it left off.",
                          "failed": "Stopped because of an error."}.get(self.state, ""))

        self.thread = threading.Thread(target=runner, daemon=True)
        self.thread.start()


def check_ollama(settings):
    try:
        models = analyze.ollama_models(settings)
    except Exception as error:
        raise RuntimeError(f"Can't reach Ollama at {settings['ollama_url']} ({error}). Is Ollama running?")
    names = set(models) | {m.split(":")[0] for m in models}
    missing = [m for m in (settings["vision_model"], settings["reasoning_model"], settings["embed_model"])
               if m not in names and m.split(":")[0] not in names]
    if missing:
        raise RuntimeError("Ollama is missing these models: " + ", ".join(missing))
    return models


# --------------------------------------------------------------------- analysis job

def run_analysis(job, settings, folders):
    db_path = settings["db_path"]
    db.ensure_schema(db_path)
    analyze.configure(settings)
    check_ollama(settings)
    conn = db.connect(db_path, check_same_thread=False)
    try:
        return _run(job, settings, folders, db_path, conn)
    finally:
        conn.close()


def _run(job, settings, folders, db_path, conn):
    cancelled = job.cancelled
    # 1. scan
    job.say("Finding footage...")
    exclude = [settings.get("organize_root")] if settings.get("organize_root") else []
    summary = media.register_folders(
        conn, folders, exclude, cancelled=cancelled,
        progress=lambda i, n, p: (job.set_step("scan", i, n), job.say("Finding footage...", p)))
    job.log(f"Found {summary['found']} files: {summary['new']} new, {summary['changed']} changed, "
            f"{summary['unchanged']} already known, {summary['duplicates']} duplicate copies")
    for error in summary["errors"][:20]:
        job.log("  could not read: " + error)
    if summary.get("missing"):
        job.log(f"{summary['missing']} clip(s) analyzed earlier are no longer in this folder; they are skipped")
    if not summary["found"]:
        job.log("No video, audio or image files in this folder. Check the folder path.")
    if cancelled():
        return None

    everything = media.assets_in_folders(conn, folders)
    images_todo = [a for a in everything if a["media_kind"] == "image" and (
        (a["pipeline_stage"] or "new") == "new"
        or (not a["organized_path"] and a["pipeline_stage"] in ("indexed", "classified", "named")
            and (json.loads(a["ai_metadata"] or "{}").get("image") or {}).get("version", 1) < images.IMAGE_VERSION))]
    assets = [a for a in everything if a["media_kind"] != "image"]     # videos and audio
    to_sample = [a for a in assets if (a["pipeline_stage"] or "new") == "new"]
    job.set_step("images", 0, len(images_todo))
    job.set_step("sample", 0, len(to_sample))

    # audio files have nothing to sample
    for asset in [a for a in to_sample if a["media_kind"] == "audio"]:
        db.set_stage(conn, asset["id"], "sampled")

    # 2. sample in background threads, 3+4. speech + describe as clips become ready
    ready = queue.Queue()
    for asset in assets:
        if asset["pipeline_stage"] in ("sampled", "transcribed") or (asset["media_kind"] == "audio"
                                                                      and asset["pipeline_stage"] == "new"):
            ready.put(asset["id"])
    video_to_sample = [a for a in to_sample if a["media_kind"] != "audio"]
    work = queue.Queue()
    for asset in video_to_sample:
        work.put(asset["id"])
    sampled_count = [len(to_sample) - len(video_to_sample)]
    job.set_step("sample", sampled_count[0])
    count_lock = threading.Lock()

    def sample_worker():
        local = db.connect(db_path, check_same_thread=False)
        try:
            while not cancelled():
                try:
                    asset_id = work.get_nowait()
                except queue.Empty:
                    return
                asset = local.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
                path = media.current_path(asset)
                try:
                    if not path:
                        raise FileNotFoundError("file is missing")
                    started = time.time()
                    info = sampler.sample_asset(local, asset, path, settings, job.procs, cancelled, job.log)
                    db.set_stage(local, asset_id, "sampled")
                    job.log(f"Sampled {asset['filename']}: {info['shots']} shots, {info['ai_frames']} frames for AI "
                            f"({info['reused']} repeats skipped) in {time.time() - started:.1f}s [{info['mode']}, "
                            f"{'GPU' if info['decode'] == 'cuda' else 'CPU'} decode]")
                    ready.put(asset_id)
                except sampler.Cancelled:
                    return
                except Exception as error:
                    db.set_stage(local, asset_id, "new", f"sampling failed: {error}")
                    job.log(f"Could not sample {asset['filename']}: {error}")
                finally:
                    with count_lock:
                        sampled_count[0] += 1
                        job.set_step("sample", sampled_count[0])
        finally:
            local.close()

    workers = [threading.Thread(target=sample_worker, daemon=True)
               for _ in range(max(1, min(4, int(settings.get("sample_workers", 2)))))]
    for worker in workers:
        worker.start()

    transcriber = Transcriber(settings, job.log)
    job.transcriber = transcriber
    if not transcriber.available:
        job.log(f"Speech transcription is off: {transcriber.reason}")
    speech_known = transcriber.available
    pending_describe = [a for a in assets if a["pipeline_stage"] in ("sampled", "transcribed")]
    job.set_step("speech", 0, len([a for a in assets if a["pipeline_stage"] in ("new", "sampled") and a["has_audio"]]))
    job.set_step("describe", 0, 0)
    frames_total = [0]
    frames_done = [0]

    def add_frames_for(asset_id):
        count = conn.execute(
            """SELECT COUNT(*) FROM frame_analyses f JOIN shots s ON s.id = f.shot_id
               WHERE s.asset_id = ? AND f.reused_from IS NULL AND f.ai_analysis_status != 'completed'""",
            (asset_id,)).fetchone()[0]
        frames_total[0] += count
        job.set_step("describe", None, frames_total[0])

    speech_done = 0
    described = 0
    speech_tried = set()
    caught_up = []
    try:
        while not cancelled():
            try:
                asset_id = ready.get(timeout=0.5)
            except queue.Empty:
                if not any(w.is_alive() for w in workers) and ready.empty():
                    break
                continue
            asset = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
            path = media.current_path(asset)
            name = asset["filename"]
            # speech
            if asset["pipeline_stage"] in ("new", "sampled"):
                if asset["has_audio"] and transcriber.available and path:
                    speech_tried.add(asset_id)
                    job.say("Transcribing speech", name)
                    try:
                        result = transcriber.transcribe(
                            path, asset["duration_seconds"] or 0,
                            progress=lambda p: job.say(f"Transcribing speech {int(p * 100)}%", name),
                            cancelled=cancelled)
                        if result is not None:
                            ratio = save_transcript(conn, asset_id, result, asset["duration_seconds"] or 0)
                            job.log(f"Speech in {name}: {len(result['segments'])} segments, "
                                    f"{int(ratio * 100)}% of the clip, language {result.get('language')}")
                    except Exception as error:
                        job.log(f"Speech failed for {name}: {error}")
                    speech_done += 1
                    job.set_step("speech", speech_done)
                elif not asset["has_audio"]:
                    conn.execute("UPDATE assets SET speech_ratio = 0 WHERE id = ?", (asset_id,))
                if cancelled():
                    break
                db.set_stage(conn, asset_id, "transcribed")
            # describe
            if asset["media_kind"] == "audio":
                db.set_stage(conn, asset_id, "described")
                continue
            add_frames_for(asset_id)
            job.say("Describing frames", name)

            def on_frame(done, total):
                frames_done[0] += 1
                job.describe_times.append(time.time())
                job.set_step("describe", frames_done[0])
                job.say(f"Describing frame {done}/{total}", name)

            if analyze.describe_frames(conn, asset_id, cancelled, on_frame, job.log):
                db.set_stage(conn, asset_id, "described")
                described += 1
        # Speech catch-up: clips with audio but no transcript from an earlier run (e.g. speech failed).
        if not cancelled() and transcriber.available:
            missing = [a for a in media.assets_in_folders(
                conn, folders, where="""duplicate_of IS NULL AND has_audio = 1 AND speech_ratio IS NULL
                   AND pipeline_stage NOT IN ('new', 'sampled')""")
                if a["id"] not in speech_tried]
            if missing:
                job.log(f"Transcribing {len(missing)} clip(s) that are missing speech from an earlier run")
                job.set_step("speech", None, (job.steps["speech"][1] or 0) + len(missing))
            for asset in missing:
                if cancelled() or not transcriber.available:
                    break
                path = media.current_path(asset)
                if not path:
                    continue
                job.say("Transcribing speech (catch-up)", asset["filename"])
                try:
                    result = transcriber.transcribe(path, asset["duration_seconds"] or 0, cancelled=cancelled)
                    if result is not None:
                        ratio = save_transcript(conn, asset["id"], result, asset["duration_seconds"] or 0)
                        caught_up.append(asset["id"])
                        job.log(f"Speech in {asset['filename']}: {len(result['segments'])} segments, "
                                f"{int(ratio * 100)}% of the clip")
                        metadata = json.loads(asset["ai_metadata"] or "{}")
                        if metadata.get("folderx_summary_version"):
                            metadata["folderx_summary_version"] = 0     # re-summarize with the speech
                            conn.execute("UPDATE assets SET ai_metadata = ? WHERE id = ?",
                                         (json.dumps(metadata, ensure_ascii=False), asset["id"]))
                            conn.commit()
                except Exception as error:
                    job.log(f"Speech failed for {asset['filename']}: {error}")
                speech_done += 1
                job.set_step("speech", speech_done)
    finally:
        transcriber.stop()
        for worker in workers:
            worker.join(timeout=1)
    if cancelled():
        return None

    # 4b. images: one vision call each (social proof, screenshots, photos)
    if images_todo:
        job.say("Reading images", "")

        def on_image(done, total, name):
            job.set_step("images", done)
            job.say(f"Reading image {done}/{total}", name)

        started = time.time()
        counts = images.analyze_images(conn, images_todo, settings, cancelled, on_image, job.log)
        if counts:
            seconds = time.time() - started
            job.log("Images: " + ", ".join(f"{n} {c}" for c, n in sorted(counts.items(), key=lambda x: -x[1]))
                    + f" in {seconds:.0f}s ({seconds / max(1, sum(counts.values())):.1f}s per image)")
        if cancelled():
            return None

    # 5. shots + whole clip (reasoning model)
    to_analyze = media.assets_in_folders(conn, folders, where="duplicate_of IS NULL AND pipeline_stage = 'described'")
    job.set_step("analyze", 0, len(to_analyze))
    for index, asset in enumerate(to_analyze, 1):
        if cancelled():
            return None
        job.say("Understanding shots and clips", asset["filename"])
        try:
            if asset["media_kind"] == "audio":
                analyze.summarize_audio_asset(conn, asset)
            else:
                known = speech_known or asset["speech_ratio"] is not None
                analyze.analyze_shots(conn, asset, known, cancelled,
                                      lambda d, t: job.say(f"Understanding shot {d}/{t}", asset["filename"]),
                                      use_ai=bool(settings.get("shot_ai")))
                if cancelled():
                    return None
                asset = conn.execute("SELECT * FROM assets WHERE id = ?", (asset["id"],)).fetchone()
                try:
                    analyze.summarize_clip(conn, asset)
                except Exception as error:
                    job.log(f"  one-call summary failed for {asset['filename']} ({str(error)[:100]}); "
                            "using the older step-by-step analysis")
                    if not analyze.analyze_asset(conn, asset["id"]):
                        raise RuntimeError("no analyzed shots")
            db.set_stage(conn, asset["id"], "analyzed")
        except Exception as error:
            db.set_stage(conn, asset["id"], "described", f"analysis failed: {error}")
            job.log(f"Analysis failed for {asset['filename']}: {error}")
        job.set_step("analyze", index)

    # 6. search index
    job.say("Building the search index", "")
    to_index = [r["id"] for r in conn.execute(
        "SELECT id FROM assets WHERE duplicate_of IS NULL AND pipeline_stage = 'analyzed'")]
    job.set_step("index", 0, 1)
    analyze.index_frames(conn, cancelled, lambda d, t: job.say(f"Indexing frames {d}/{t}", ""))
    analyze.index_transcripts(conn, to_index + [a for a in caught_up if a not in to_index], cancelled)
    if cancelled():
        return None
    for asset_id in to_index:
        db.set_stage(conn, asset_id, "indexed")
    job.set_step("index", 1)

    # 6b. clips summarized with older instructions (and not organized yet) get a fresh summary
    outdated = []
    for asset in media.assets_in_folders(
            conn, folders, where="""duplicate_of IS NULL AND organized_path IS NULL AND media_kind = 'video'
               AND pipeline_stage IN ('indexed', 'classified', 'named')"""):
        metadata = json.loads(asset["ai_metadata"] or "{}")
        if (metadata.get("folderx_classification") or {}).get("source") == "clip_summary" and \
                metadata.get("folderx_summary_version", 1) < analyze.SUMMARY_VERSION:
            outdated.append(asset)
    for index, asset in enumerate(outdated, 1):
        if cancelled():
            return None
        job.say(f"Updating clip summaries {index}/{len(outdated)}", asset["filename"])
        try:
            analyze.summarize_clip(conn, asset)
        except Exception as error:
            job.log(f"  could not update the summary of {asset['filename']}: {str(error)[:100]}")
    if outdated:
        job.log(f"Updated {len(outdated)} clip summaries to the latest instructions")

    # 7. folders + names
    job.say("Choosing folders", "")
    job.set_step("classify", 0, 2)
    classify.classify_library(conn, settings, cancelled,
                              lambda d, t: job.say(f"Choosing folders {d}/{t}", ""), job.log, folders=folders)
    job.set_step("classify", 1)
    if cancelled():
        return None
    job.say("Naming clips", "")
    classify.name_library(conn, cancelled, lambda d, t: job.say(f"Naming clips {d}/{t}", ""), job.log)
    job.set_step("classify", 2)

    # library manifest for AI tools (does not touch the footage)
    try:
        organize.manifest_generator.print = analyze._quiet
        organize.manifest_generator.generate_manifest(db_path=db_path, output_root=config.CACHE_DIR / "library")
    except Exception as error:
        job.log(f"Manifest not written: {error}")
    stats = db.library_stats(conn, folders)
    images_part = f"{stats['images']} images, " if stats.get("images") else ""
    job.log(f"This folder: {stats['assets'] - stats.get('images', 0)} clips, {images_part}{stats['hours']} h, "
            f"{stats['shots'] - stats.get('images', 0)} shots, "
            f"{stats['frames_described']} frames described, {stats['errors']} with problems")
    return stats


# --------------------------------------------------------------------- organize job

def run_organize(job, settings, root, mode):
    db_path = settings["db_path"]
    conn = db.connect(db_path, check_same_thread=False)
    try:
        job.say(f"Organizing ({'links' if mode == 'link' else 'moving'})", root)
        result = organize.execute(conn, db_path, root, mode, job.cancelled,
                                  lambda d, t: job.say(f"Organizing {d}/{t}", root), job.log,
                                  folders=settings.get("sources") or None)
        job.log(f"Organized {result['done']} clips, {result['failed']} failed")
        for error in result["errors"][:30]:
            job.log("  " + error)
        return result
    finally:
        conn.close()
