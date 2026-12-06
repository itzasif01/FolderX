"""FolderX: local AI footage organizer.

  .\\.venv\\Scripts\\python.exe .\\app\\folderx_app.py                 open the app (own window; browser if pywebview is missing)
  .\\.venv\\Scripts\\python.exe .\\app\\folderx_app.py ui              open the app in the browser
  .\\.venv\\Scripts\\python.exe .\\app\\folderx_app.py bench VIDEO     speed test on one video (changes nothing)
  .\\.venv\\Scripts\\python.exe .\\app\\folderx_app.py run FOLDER ...  analyze folders without the UI
  .\\.venv\\Scripts\\python.exe .\\app\\folderx_app.py search "query"  search, prints JSON (for AI tools)
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if len(sys.argv) > 1 and sys.argv[1] == "--self-check":
    # build check: can the packaged app load everything it needs?
    problems = []
    for module in ("numpy", "sqlite3", "csv", "webview", "faster_whisper", "ctranslate2",
                   "frame_analyzer", "search_indexer", "manifest_generator", "filename_generator",
                   "fx.server", "fx.pipeline", "fx.setup", "fx.desktop", "fx.images"):
        try:
            __import__(module)
            print("  ok     " + module)
        except Exception as error:
            problems.append(module)
            print(f"  MISSING {module}: {error}")
    from fx import config as _config
    print("  ui folder:", (_config.APP_DIR / "ui" / "index.html").is_file(), "| data folder:", _config.WORKSPACE)
    sys.exit(1 if problems else 0)

if len(sys.argv) > 1 and sys.argv[1] == "--whisper-helper":
    # packaged app: folderx-helper.exe --whisper-helper MODEL DEVICE runs the speech helper
    sys.argv = [sys.argv[0]] + sys.argv[2:]
    from fx import whisper_helper
    whisper_helper.main()
    sys.exit(0)

from fx import analyze, config, db, media, pipeline, sampler, search, server  # noqa: E402


def _fmt(seconds):
    return f"{seconds / 60:.1f} min" if seconds >= 90 else f"{seconds:.1f} s"


RECOMMENDED = {}


def bench(video, settings, describe=3, save=False):
    """Speed test on one video. Read-only: the video and the databases are not changed
    (with --save, only the app's settings file is updated)."""
    from concurrent.futures import ThreadPoolExecutor
    video = os.path.abspath(video)
    print(f"\nSpeed test: {video}\n(read-only: the video and your databases are not changed)\n")
    info = media.probe(video)
    duration = info["duration"]
    size_gb = os.path.getsize(video) / 1e9
    stream = sampler.video_stream_info(video)
    gop = sampler.probe_gop(video)
    print(f"Length {duration / 60:.1f} min, {info['width']}x{info['height']} {info['video_codec']} "
          f"{info.get('pix_fmt')}, {size_gb:.2f} GB, audio: {'yes' if info['has_audio'] else 'no'}")
    if gop:
        kind = ("all-intra (every frame is a full picture)" if gop["key_ratio"] >= 0.5
                else f"long-GOP, a full picture every {gop['keyframe_gap']} s")
        print(f"File structure: {kind}")
    print(f"GPU can decode this format: {'yes' if sampler.gpu_can_decode(stream['codec'], stream['pix_fmt']) else 'no'}")

    params = config.sampling_params(settings)
    print("\n1) Reading the video (tiny frames, about one per second)")
    # Disk speed: read up to 1 GB of the file without decoding.
    started, read_bytes = time.time(), 0
    with open(video, "rb") as handle:
        while read_bytes < 1024 ** 3:
            block = handle.read(16 * 1024 * 1024)
            if not block:
                break
            read_bytes += len(block)
    disk_seconds = max(time.time() - started, 1e-3)
    disk_mb = read_bytes / disk_seconds / 1e6
    print(f"   disk read speed: {disk_mb:.0f} MB/s (the whole file in {os.path.getsize(video) / 1e6 / disk_mb:.1f} s;"
          f" may be faster than real if Windows had it cached)")
    started = time.time()
    subprocess.run([config.ffmpeg_bin(), "-v", "error", "-i", video, "-map", "0:v:0", "-c", "copy", "-f", "null", "-"],
                   capture_output=True)
    print(f"   reading packets without decoding: {time.time() - started:.1f} s")
    method_times = []
    for method in sampler.candidate_methods(duration, params["check_every"], gop):
        started = time.time()
        try:
            samples = sampler.read_samples(video, method, params["check_every"], duration, stream["fps"], gop)
            seconds = time.time() - started
            if len(samples) >= max(1, int(duration / params["check_every"]) // 3):
                method_times.append((seconds, method))
            print(f"   {sampler.METHODS_HELP[method]:<58} {seconds:6.1f} s  ({len(samples)} checks, "
                  f"{duration / max(seconds, 0.01):.0f}x real time)")
        except Exception as error:
            print(f"   {sampler.METHODS_HELP[method]:<58} not available ({str(error).strip().splitlines()[-1][:70]})")

    if method_times:
        # remember the fastest for this camera format (the app uses the same memory)
        sampler._remember_choice(sampler.format_signature(stream, gop), min(method_times)[1])
    tmp = Path(tempfile.mkdtemp(prefix="folderx_bench_"))
    started = time.time()
    plan, plan_info = sampler.plan_video(video, duration, params, settings.get("hwaccel", "auto"),
                                         log=lambda *a: None, jpeg_dir=tmp / "read",
                                         jpeg_width=int(settings.get("frame_width", 768)))
    plan_seconds = time.time() - started
    limit_text = (f"up to {params['per_minute']:g} frames/min" if params.get("per_minute") else "")
    print(f"\n2) Full read + finding shots + saving frame images ({settings.get('preset')} preset, {limit_text}): "
          f"{plan_info['shots']} shots, {plan_info['ai_frames']} frames for the AI "
          f"({plan_info['reused']} repeats skipped, {plan_info.get('merged_for_budget', 0)} merged to stay in budget). "
          f"Method: {sampler.METHODS_HELP.get(plan_info['mode'], plan_info['mode'])}. Took {plan_seconds:.1f} s:")
    print(f"   read + save images {plan_info['coarse_seconds']:.1f} s, "
          f"cut checks {plan_info.get('cut_check_seconds', 0):.1f} s ({plan_info.get('cut_checks', 0)} checked), "
          f"rest {max(0.0, plan_seconds - plan_info['coarse_seconds'] - plan_info.get('cut_check_seconds', 0)):.1f} s")
    frames = []
    started = time.time()
    for index, moment in enumerate(m for s in plan for m in s["moments"] if m["reuse_of"] is None):
        out = tmp / f"f{index:03d}.jpg"
        if moment.get("jpg") and os.path.isfile(moment["jpg"]):
            shutil.copyfile(moment["jpg"], out)
            frames.append(str(out))
        elif sampler.extract_jpg(video, moment["t"], out, int(settings.get("frame_width", 768))):
            frames.append(str(out))
    extract_seconds = time.time() - started

    vision_per_frame, results = None, {}
    clip_seconds = None
    if describe and frames:
        try:
            pipeline.check_ollama(settings)
            analyze.configure(settings)
            import frame_analyzer
            pick = lambda n: (frames * 6)[:n]
            print(f"\n3) Vision AI ({settings['vision_model']})")
            started = time.time()
            analyze.describe_batch(pick(1))
            print(f"   loading the model + first answer: {time.time() - started:.1f} s (not counted)")

            failed_sizes = set()

            def timed(label, fn, n):
                started = time.time()
                try:
                    answer = fn()
                    seconds = time.time() - started
                    stats = getattr(analyze.LAST_STATS, "stats", {}) or {}
                    results[label] = seconds / n
                    print(f"   {label:<34} {seconds:5.1f} s for {n} -> {seconds / n:4.1f} s per frame"
                          + (f"   [{stats.get('output_tokens')} tokens written in {stats.get('output_seconds')} s,"
                             f" image read in {stats.get('prompt_seconds')} s]" if stats else ""))
                    return answer
                except Exception as error:
                    failed_sizes.add(n)
                    print(f"   {label:<34} failed: {str(error)[:100]}")

            timed("old prompt, 1 frame per call", lambda: frame_analyzer.call_ollama(pick(1)[0]), 1)
            timed("short answers, 1 frame per call", lambda: analyze.describe_batch(pick(1)), 1)
            answer4 = timed("short answers, 4 frames per call", lambda: analyze.describe_batch(pick(4)), 4)
            timed("short answers, 6 frames per call", lambda: analyze.describe_batch(pick(6)), 6)
            def parallel(per_call, calls):
                label = f"{per_call} per call, {calls} calls at once"
                started = time.time()
                try:
                    with ThreadPoolExecutor(max_workers=calls) as pool:
                        list(pool.map(lambda _: analyze.describe_batch(pick(per_call)), range(calls)))
                    seconds = time.time() - started
                    total = per_call * calls
                    results[label] = seconds / total
                    print(f"   {label:<34} {seconds:5.1f} s for {total} -> {seconds / total:4.1f} s per frame")
                except Exception as error:
                    failed_sizes.add(per_call)
                    print(f"   {label:<34} failed: {str(error)[:100]}")

            for per_call, calls in ((4, 2), (6, 2), (4, 3), (6, 3)):
                parallel(per_call, calls)
            print("   (calls at once only help if Ollama runs requests in parallel; it did if those rows are faster)")
            if answer4:
                print("   sample answer:", answer4[0]["description"][:110])
            sizes = {"old prompt, 1 frame per call": 1, "short answers, 1 frame per call": 1,
                     "short answers, 4 frames per call": 4, "short answers, 6 frames per call": 6,
                     "4 per call, 2 calls at once": 4, "6 per call, 2 calls at once": 6,
                     "4 per call, 3 calls at once": 4, "6 per call, 3 calls at once": 6}
            reliable = {k: v for k, v in results.items() if sizes.get(k) not in failed_sizes}
            if failed_sizes:
                print(f"   not recommended (answers were incomplete at least once): "
                      f"{', '.join(str(n) for n in sorted(failed_sizes))} frames per call")
            best_label = None
            if reliable:
                fastest = min(reliable.values())
                # within 5% of the fastest, prefer fewer frames per call (more reliable, more detail)
                near = [k for k, v in reliable.items() if v <= fastest * 1.05]
                best_label = min(near, key=lambda k: (sizes.get(k, 9), reliable[k]))
                results = reliable
            if best_label:
                vision_per_frame = results[best_label]
                print(f"   fastest: {best_label} ({vision_per_frame:.1f} s per frame)")
                choice = {"old prompt, 1 frame per call": (1, 1), "short answers, 1 frame per call": (1, 1),
                          "short answers, 4 frames per call": (4, 1), "short answers, 6 frames per call": (6, 1),
                          "4 per call, 2 calls at once": (4, 2), "6 per call, 2 calls at once": (6, 2),
                          "4 per call, 3 calls at once": (4, 3), "6 per call, 3 calls at once": (6, 3)}[best_label]
                RECOMMENDED.update({"frames_per_call": choice[0], "vision_parallel": choice[1],
                                    "measured_seconds_per_frame": round(vision_per_frame, 2)})

            evidence = {"duration_seconds": round(duration, 1), "has_audio": bool(info["has_audio"]),
                        "speech_ratio": "unknown",
                        "moments": [{"time": f"{i * 5}-{i * 5 + 5}s", "seen": a["description"]}
                                    for i, a in enumerate(answer4 or [])],
                        "transcript_excerpt": ""}
            print("\n4) One summary + folder + name call per clip")
            for model in dict.fromkeys([settings["reasoning_model"], settings["vision_model"]]):
                started = time.time()
                try:
                    analyze.ollama_json(model, analyze.CLIP_PROMPT + json.dumps(evidence), max_tokens=450)
                    analyze.ollama_json(model, analyze.CLIP_PROMPT + json.dumps(evidence), max_tokens=450)
                    seconds = (time.time() - started) / 2
                    print(f"   {model:<20} {seconds:5.1f} s per clip (average of 2, includes model loading once)")
                    if model == settings["reasoning_model"]:
                        clip_seconds = seconds
                except Exception as error:
                    print(f"   {model:<20} failed: {str(error)[:100]}")
        except Exception as error:
            print(f"   AI tests skipped: {error}")
    shutil.rmtree(tmp, ignore_errors=True)

    hours = max(duration / 3600, 1e-6)
    print("\n5) Estimate for 1 hour of footage like this (this machine, these settings)")
    read = plan_seconds / hours
    save = extract_seconds / hours
    print(f"   reading video, shots, images:  {_fmt(read + save)}")
    total = read + save
    if vision_per_frame:
        vision = plan_info["ai_frames"] / hours * vision_per_frame
        total += vision
        print(f"   vision AI:                     {_fmt(vision)}  ({plan_info['ai_frames'] / hours:.0f} frames)")
    if clip_seconds:
        clips = 3600 / max(duration, 1)
        total += clips * clip_seconds
        print(f"   clip summaries:                {_fmt(clips * clip_seconds)}  ({clips:.0f} clips of this length)")
    print(f"   total (without speech-to-text): {_fmt(total)}  ->  {3600 / max(total, 1):.1f}x faster than watching")
    if RECOMMENDED:
        print(f"\nBest settings found: {RECOMMENDED['frames_per_call']} frames per call, "
              f"{RECOMMENDED['vision_parallel']} call(s) at once.")
        if save:
            current = config.load_settings()
            current.update(RECOMMENDED)
            config.save_settings(current)
            print("Saved. The app will use these from now on.")
        else:
            print("Run the speed test again with --save to make the app use them.")
    print("\nTry other presets with --preset fast or --preset detailed.\n")


def run_headless(folders, settings):
    settings = dict(settings)
    settings["sources"] = [os.path.abspath(f) for f in folders]
    job = pipeline.Job()
    job.start("analyze", pipeline.run_analysis, settings, settings["sources"])
    try:
        while job.busy():
            time.sleep(2)
            status = job.status()
            print(f"\r{status['percent'] or 0:5.1f}%  {status['message'][:70]:<70}", end="", flush=True)
    except KeyboardInterrupt:
        print("\nStopping...")
        job.stop()
        job.thread.join()
    print(f"\n{job.status()['state']}: {job.status().get('result')}")


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")   # odd filenames must never crash logging
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="FolderX local footage organizer")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("desktop", help="open the app in its own window (default)")
    ui = sub.add_parser("ui", help="open the app in the browser")
    ui.add_argument("--port", type=int, default=8770)
    ui.add_argument("--no-browser", action="store_true")
    b = sub.add_parser("bench", help="speed test on one video")
    b.add_argument("video")
    b.add_argument("--describe", type=int, default=3, help="0 = skip the AI tests")
    b.add_argument("--save", action="store_true", help="save the fastest AI settings for the app")
    b.add_argument("--vision-model", help="try another installed vision model (test only)")
    b.add_argument("--per-minute", type=float, help="most AI frames per minute of footage (test only)")
    b.add_argument("--reasoning-model", help="try another installed model for clip summaries (test only)")
    r = sub.add_parser("run", help="analyze folders without the UI")
    r.add_argument("folders", nargs="+")
    s = sub.add_parser("search", help="search the library, print JSON")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--kind", choices=["all", "visual", "speech"], default="all")
    s.add_argument("--min-score", type=float, default=search.MIN_SCORE,
                   help="hide results scoring below this (default %(default)s)")
    for p in (ui, b, r, s):
        p.add_argument("--db", help="database file (default: database/folderx_library.db)")
        p.add_argument("--preset", choices=list(config.PRESETS))
    args = parser.parse_args()
    settings = config.load_settings()
    if getattr(args, "db", None):
        settings["db_path"] = os.path.abspath(args.db)
    if getattr(args, "preset", None):
        settings["preset"] = args.preset
    protected = {os.path.normcase(str(config.DATABASE_DIR / n)) for n in ("folderx.db", "folderx_diverse_test.db")}
    if os.path.normcase(os.path.abspath(settings["db_path"])) in protected:
        sys.exit("Refusing to use the older FolderX databases. Use a new database file.")
    from fx import desktop
    command = args.command or ("desktop" if desktop.available() else "ui")
    if command == "bench":
        if args.vision_model:
            settings["vision_model"] = args.vision_model
        if args.per_minute:
            settings["frames_per_minute"] = args.per_minute
        if args.reasoning_model:
            settings["reasoning_model"] = args.reasoning_model
        bench(args.video, settings, args.describe, args.save)
    elif command == "run":
        db.ensure_schema(settings["db_path"])
        run_headless(args.folders, settings)
    elif command == "search":
        db.ensure_schema(settings["db_path"])
        analyze.configure(settings)
        conn = db.connect(settings["db_path"])
        try:
            print(json.dumps(search.search(conn, settings["db_path"], args.query, args.limit, args.kind,
                                           min_score=args.min_score),
                             indent=2, ensure_ascii=False))
        finally:
            conn.close()
    elif command == "desktop":
        desktop.run(settings)
    else:
        server.SETTINGS.update(settings)
        server.serve(port=getattr(args, "port", 8770), open_browser=not getattr(args, "no_browser", False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        if not config.FROZEN:
            raise
        # packaged app has no console: keep the error and tell the user where it is
        import traceback
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_file = config.LOG_DIR / "folderx.log"
        with open(log_file, "a", encoding="utf-8") as log:
            log.write(time.strftime("\n%Y-%m-%d %H:%M:%S FolderX crashed:\n") + traceback.format_exc())
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, f"FolderX could not start.\n\nDetails: {log_file}", "FolderX", 0x10)
        sys.exit(1)
