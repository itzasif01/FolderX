"""Coarse-to-fine frame sampling.

1. Coarse pass: one FFmpeg run reads (by default) only keyframes, keeps at most
   one per `check_every` seconds and shrinks each to 32x18 pixels. This is fast
   because most of the video is never decoded.
2. Each tiny frame gets a cheap fingerprint (layout + colour + brightness).
3. Big jumps between neighbours are candidate cuts; each one is checked by
   decoding only the short window around it to find the exact cut frame and to
   tell a real cut from a camera move.
4. Inside each shot, frames that look alike are grouped into "moments". A new
   moment starts when the picture changes enough or `max_gap` seconds pass.
5. Only one frame per moment is saved at full size for the vision model, and a
   moment that looks like one already described in the same video reuses that
   description instead of calling the model again.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import config

FP_W, FP_H = 32, 18
FRAME_BYTES = FP_W * FP_H * 3
CUT_DISTANCE = 0.32          # min jump between samples to suspect a cut
CUT_RELATIVE = 2.5           # ...and how much bigger than recent motion it must be
HARD_CUT_STEP = 0.16         # frame-to-frame jump that confirms a real cut
REUSE_DISTANCE = 0.06        # moments this similar share one description
MIN_SHOT = 0.5               # seconds; shorter shots merge into the previous one


_GPU_STATE = {"broken": False}


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------- fingerprint

def fingerprint(rgb):
    """rgb: (H, W, 3) uint8 -> 640-byte fingerprint (gray layout + colour histogram)."""
    rgb = rgb.astype(np.float32)
    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    quant = np.clip((rgb / 64.0).astype(np.int32), 0, 3)
    bins = quant[..., 0] * 16 + quant[..., 1] * 4 + quant[..., 2]
    hist = np.bincount(bins.ravel(), minlength=64).astype(np.float32)
    hist = hist / hist.sum() * 255.0
    return np.concatenate([np.clip(gray, 0, 255).astype(np.uint8).ravel(),
                           np.clip(hist, 0, 255).astype(np.uint8)]).tobytes()


def _unpack(fp):
    arr = np.frombuffer(fp, dtype=np.uint8)
    gray = arr[:FP_W * FP_H].astype(np.float32)
    hist = arr[FP_W * FP_H:].astype(np.float32)
    total = hist.sum()
    return gray, (hist / total if total else hist)


def distance(fp_a, fp_b):
    """0 = identical, ~1 = completely different."""
    ga, ha = _unpack(fp_a)
    gb, hb = _unpack(fp_b)
    sa, sb = ga.std(), gb.std()
    ca, cb = ga - ga.mean(), gb - gb.mean()
    denom = float(np.sqrt((ca * ca).sum() * (cb * cb).sum()))
    corr = float((ca * cb).sum() / denom) if denom > 1e-6 else 1.0
    texture = min(1.0, min(sa, sb) / 12.0)       # flat frames: layout means little
    structure = texture * (1.0 - corr) / 2.0
    colour = 0.5 * float(np.abs(ha - hb).sum())
    brightness = abs(float(ga.mean()) - float(gb.mean())) / 255.0
    return 0.45 * structure + 0.40 * colour + 0.15 * brightness


# --------------------------------------------------------------------- ffmpeg helpers

def _hw_args(hwaccel):
    return ["-hwaccel", "cuda"] if hwaccel == "cuda" else []


def _read_tiny_frames(cmd, proc_holder=None, cancelled=lambda: False, timeout=None):
    """Run FFmpeg that writes raw 32x18 frames to stdout and `showinfo` lines to
    stderr. Returns [(pts_time, fingerprint)]."""
    with tempfile.TemporaryFile() as err_file:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file, stdin=subprocess.DEVNULL)
        if proc_holder is not None:
            proc_holder.append(proc)
        fingerprints = []
        started = time.time()
        try:
            while True:
                if cancelled():
                    proc.kill()
                    raise Cancelled()
                if timeout and time.time() - started > timeout:
                    proc.kill()
                    raise RuntimeError(f"FFmpeg took longer than {int(timeout)}s")
                chunk = proc.stdout.read(FRAME_BYTES)
                if not chunk or len(chunk) < FRAME_BYTES:
                    break
                frame = np.frombuffer(chunk, dtype=np.uint8).reshape(FP_H, FP_W, 3)
                fingerprints.append(fingerprint(frame))
            proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
            if proc_holder is not None and proc in proc_holder:
                proc_holder.remove(proc)
        err_file.seek(0)
        stderr = err_file.read().decode("utf-8", "replace")
    times = []
    for line in stderr.splitlines():
        if "pts_time:" in line and "Parsed_showinfo" in line:
            try:
                times.append(float(line.split("pts_time:")[1].split()[0]))
            except (ValueError, IndexError):
                pass
    if proc.returncode != 0 and not fingerprints:
        raise RuntimeError(stderr.strip()[-400:] or f"ffmpeg exit {proc.returncode}")
    count = min(len(times), len(fingerprints))
    return list(zip(times[:count], fingerprints[:count]))


def probe_gop(path, seconds=15.0):
    """Read packet headers only (no decoding) for the first seconds of the video.
    Returns how often full pictures (keyframes) occur."""
    try:
        out = subprocess.run(
            [config.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-read_intervals", f"%+{seconds:.0f}",
             "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=120)
    except Exception:
        return None
    times, keys = [], []
    for line in out.stdout.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 2:
            continue
        try:
            t = float(parts[0])
        except ValueError:
            continue
        times.append(t)
        if "K" in parts[1]:
            keys.append(t)
    if len(times) < 5:
        return None
    keys.sort()
    gaps = np.diff(keys) if len(keys) > 1 else np.array([seconds])
    return {"packets": len(times), "keyframes": len(keys), "key_ratio": round(len(keys) / len(times), 3),
            "keyframe_gap": round(float(np.median(gaps)), 3) if len(gaps) else None,
            "first_key": keys[0] if keys else 0.0}


METHODS_HELP = {
    "keyframes": "decode keyframes only",
    "key-drop": "drop unneeded frames before decoding (keyframes, spaced out)",
    "intra-drop": "drop unneeded frames before decoding (all-intra)",
    "seek": "jump straight to the needed frames",
    "all": "decode every frame",
}


def _outputs(tiny_chain, jpeg_dir, jpeg_width):
    """Filter graph + output arguments: tiny frames to stdout, and optionally the same
    frames as medium-size JPEGs (so frames never have to be read a second time)."""
    tiny = f"scale={FP_W}:{FP_H}:flags=area,format=rgb24,showinfo"
    if not jpeg_dir:
        vf = f"{tiny_chain},{tiny}" if tiny_chain else tiny
        return ["-vf", vf, "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    head = f"[0:v:0]{tiny_chain}," if tiny_chain else "[0:v:0]"
    graph = (f"{head}split=2[a][b];[a]{tiny}[tiny];"
             f"[b]scale='min({jpeg_width},iw)':-2:flags=bilinear,format=yuvj420p[big]")
    return ["-filter_complex", graph,
            "-map", "[tiny]", "-fps_mode", "passthrough", "-f", "rawvideo", "-",
            "-map", "[big]", "-fps_mode", "passthrough", "-q:v", "3", "-start_number", "0",
            str(Path(jpeg_dir) / "s%06d.jpg")]


def read_samples(path, method, check_every, duration, fps=None, gop=None, hwaccel="none",
                 jpeg_dir=None, jpeg_width=768, limit=None, proc_holder=None, cancelled=lambda: False):
    """Read one tiny frame about every `check_every` seconds with the given method.
    Returns [(t, fingerprint, jpeg_path_or_None)] with t as FFmpeg reports it."""
    fps = fps or 25.0
    # Allow a little slack so keyframes that are not exactly check_every apart are still used
    # (e.g. keyframes every 0.5 s give one check per ~1 s, not per 1.5 s).
    step = ((gop or {}).get("keyframe_gap") or 0) if method in ("keyframes", "key-drop") else 1.0 / fps
    slack = min(step / 2.0, check_every * 0.25)
    select = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{check_every - slack:.3f})'"
    if jpeg_dir:
        Path(jpeg_dir).mkdir(parents=True, exist_ok=True)
    base = [config.ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "info", "-y"]
    span = min(duration, limit) if limit else duration
    timeout = max(600.0, span * 3.0)
    list_path = None
    times = None
    try:
        if method == "seek":
            # One entry per needed frame. For long-GOP files the times are snapped to the
            # keyframe pattern so each jump decodes a single picture.
            gap = (gop or {}).get("keyframe_gap") or 0
            first = (gop or {}).get("first_key") or 0.0
            if gop and gop.get("key_ratio", 1) < 0.5 and gap > 0:
                step = gap * max(1, round(check_every / gap))
            else:
                step = check_every
            times, t = [], first if gop and gop.get("key_ratio", 1) < 0.5 else 0.0
            while t < max(span - 0.5 / fps, 0.001):
                times.append(round(round(t * fps) / fps, 6))
                t += step
            if not times:
                return []
            half = 0.5 / fps
            safe_path = str(Path(path).absolute()).replace("\\", "/").replace("'", "'\\''")
            with tempfile.NamedTemporaryFile("w", suffix=".ffconcat", delete=False, encoding="utf-8") as listing:
                listing.write("ffconcat version 1.0\n")
                for t in times:
                    listing.write(f"file '{safe_path}'\ninpoint {max(0.0, t - 0.2 / fps):.6f}\n"
                                  f"outpoint {t + half:.6f}\n")
                list_path = listing.name
            cmd = base + ["-f", "concat", "-safe", "0", "-i", list_path, "-an", "-sn", "-dn"]
            cmd += _outputs("", jpeg_dir, jpeg_width)
        else:
            cmd = list(base) + _hw_args(hwaccel)
            chain = select
            if method == "keyframes":
                cmd += ["-skip_frame", "nokey"]
            elif method == "intra-drop":
                every = max(1, int(round(fps * check_every)))
                cmd += ["-bsf:v", f"noise=drop=not(eq(mod(n\\,{every})\\,0))"]
                chain = ""
            elif method == "key-drop":
                gap = (gop or {}).get("keyframe_gap") or 0.5
                window = max(check_every, gap)
                cmd += ["-skip_frame", "nokey",
                        "-bsf:v", f"noise=drop=not(key)+gte(mod(pts*tb\\,{window:.4f})\\,{gap * 0.9:.4f})"]
            if limit:
                cmd += ["-t", f"{limit:.2f}"]
            cmd += ["-i", str(path), "-an", "-sn", "-dn"]
            cmd += _outputs(chain, jpeg_dir, jpeg_width)
        frames = _read_tiny_frames(cmd, proc_holder, cancelled, timeout)
    finally:
        if list_path:
            os.unlink(list_path)
    jpegs = sorted(Path(jpeg_dir).glob("s*.jpg")) if jpeg_dir else []
    result = []
    if method == "seek":
        if len(frames) == len(times):
            # one frame per listed time, in list order
            for i, (_, fp) in enumerate(frames):
                result.append((times[i], fp, str(jpegs[i]) if i < len(jpegs) else None))
        else:
            segment = 0.5 / fps + 0.2 / fps
            seen = set()
            for i, (pts, fp) in enumerate(frames):
                index = int(pts / segment + 0.25)
                if 0 <= index < len(times) and index not in seen:
                    seen.add(index)
                    result.append((times[index], fp, str(jpegs[i]) if i < len(jpegs) else None))
            result.sort(key=lambda r: r[0])
    else:
        for i, (t, fp) in enumerate(frames):
            result.append((t, fp, str(jpegs[i]) if i < len(jpegs) else None))
    return result


def coarse_pass(path, check_every, keyframes_only=True, hwaccel="none",
                proc_holder=None, cancelled=lambda: False, duration=0.0, mode=None, fps=None, gop=None):
    """Kept for the speed test and older callers: [(t, fingerprint)]."""
    mode = mode or ("keyframes" if keyframes_only else "all")
    return [(t, fp) for t, fp, _ in read_samples(path, mode, check_every, duration, fps, gop, hwaccel,
                                                 proc_holder=proc_holder, cancelled=cancelled)]


def seek_pass(path, check_every, duration, fps, proc_holder=None, cancelled=lambda: False, gop=None):
    return [(t, fp) for t, fp, _ in read_samples(path, "seek", check_every, duration, fps, gop,
                                                 proc_holder=proc_holder, cancelled=cancelled)]


def refine_cut(path, t0, t1, start_offset=0.0, hwaccel="none", quick=False):
    """Decode only [t0, t1] (relative seconds) and return (cut_time, biggest frame-to-frame jump).
    quick=True skips B-frames: cut time within a few frames, far less decoding."""
    span = max(0.05, t1 - t0) + 0.08
    seek = max(0.0, t0 - 0.04)
    cmd = [config.ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "info"]
    cmd += _hw_args(hwaccel)
    if quick:
        cmd += ["-skip_frame", "bidir"]
    # Input seek: output timestamps restart at 0 at the seek point.
    cmd += ["-ss", f"{seek:.3f}", "-i", str(path), "-t", f"{span:.3f}",
            "-map", "0:v:0", "-an", "-vf", f"scale={FP_W}:{FP_H}:flags=area,format=rgb24,showinfo",
            "-f", "rawvideo", "-"]
    try:
        frames = _read_tiny_frames(cmd, timeout=60)
    except (RuntimeError, OSError):
        return t1, None
    frames = [(seek + t, fp) for t, fp in frames]
    frames = [f for f in frames if t0 - 0.05 <= f[0] <= t1 + 0.05]
    if len(frames) < 2:
        return t1, None
    best_jump, best_time = -1.0, t1
    for (ta, fa), (tb, fb) in zip(frames, frames[1:]):
        jump = distance(fa, fb)
        if jump > best_jump:
            best_jump, best_time = jump, tb
    return best_time, best_jump


def extract_jpg(path, t, out_path, width=768, hwaccel="none"):
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.stem + ".part.jpg")
    cmd = [config.ffmpeg_bin(), "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    cmd += ["-ss", f"{max(0.0, t):.3f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
            "-vf", f"scale='min({width},iw)':-2", "-q:v", "3", str(tmp)]
    result = subprocess.run(cmd, capture_output=True, timeout=180)
    if result.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
        os.replace(tmp, out_path)
        return True
    tmp.unlink(missing_ok=True)
    return False


def video_stream_info(path):
    """fps, codec and pixel format of the first video stream."""
    info = {"fps": None, "codec": None, "pix_fmt": None}
    try:
        out = subprocess.run(
            [config.ffprobe_bin(), "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=avg_frame_rate,r_frame_rate,codec_name,pix_fmt", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60)
        stream = (json.loads(out.stdout or "{}").get("streams") or [{}])[0]
        info["codec"], info["pix_fmt"] = stream.get("codec_name"), stream.get("pix_fmt") or ""
        for key in ("avg_frame_rate", "r_frame_rate"):
            num, _, den = (stream.get(key) or "0/0").partition("/")
            if float(den or 0) > 0 and float(num) > 0:
                info["fps"] = float(num) / float(den)
                break
    except Exception:
        pass
    return info


def gpu_can_decode(codec, pix_fmt):
    """NVIDIA cards before the RTX 50 series can't decode 4:2:2 or 4:4:4 video,
    or 10-bit H.264 (common in mirrorless camera files). Trying wastes time."""
    pix_fmt = pix_fmt or ""
    if "422" in pix_fmt or "444" in pix_fmt:
        return False
    if codec == "h264" and ("10" in pix_fmt or "12" in pix_fmt):
        return False
    return codec in ("h264", "hevc", "av1", "vp9", "mpeg2video", "vc1", "mpeg4")


def start_time_of(path):
    try:
        out = subprocess.run(
            [config.ffprobe_bin(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=start_time:format=start_time", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60)
        data = json.loads(out.stdout or "{}")
        for source in (data.get("streams") or [{}])[0], data.get("format") or {}:
            value = source.get("start_time")
            if value not in (None, "N/A"):
                return float(value)
    except Exception:
        pass
    return 0.0


# --------------------------------------------------------------------- grouping

def find_shots(samples, duration, refine=None, workers=3, min_jump=CUT_DISTANCE * 0.75, stats=None):
    """samples: [(t, fp, ...)] sorted. Returns [(start, end)] covering [0, duration]."""
    if not samples:
        return [(0.0, duration)]
    jumps = [distance(a[1], b[1]) for a, b in zip(samples, samples[1:])]
    candidates = []
    for i, jump in enumerate(jumps):
        recent = jumps[max(0, i - 5):i]
        baseline = float(np.median(recent)) if recent else 0.0
        if refine is None:
            if jump < CUT_DISTANCE or jump < CUT_RELATIVE * baseline:
                continue
        elif jump < min_jump or jump < 1.4 * baseline:
            continue        # smaller changes become new moments inside the shot, not cuts
        candidates.append((samples[i][0], samples[i + 1][0]))
    started = time.time()
    if refine is None:
        checked = [(t1, None) for _, t1 in candidates]
    elif len(candidates) > 1 and workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            checked = list(pool.map(lambda c: refine(*c), candidates))
    else:
        checked = [refine(*c) for c in candidates]
    cuts = [cut for cut, step in checked if step is None or step >= HARD_CUT_STEP]
    if stats is not None:
        stats.update({"cut_checks": len(candidates), "cut_check_seconds": round(time.time() - started, 2)})
    bounds = [0.0]
    for cut in sorted(cuts):
        if cut - bounds[-1] >= MIN_SHOT and duration - cut >= MIN_SHOT:
            bounds.append(cut)
    bounds.append(max(duration, bounds[-1] + 0.001))
    return list(zip(bounds, bounds[1:]))


def group_moments(shot_samples, start, end, change, max_gap, min_moment=0.0):
    """Split one shot into moments. Returns [{start, end, t, fp}]."""
    if not shot_samples:
        return [{"start": start, "end": end, "t": (start + end) / 2.0, "fp": None, "jpg": None}]
    groups = [[shot_samples[0]]]
    for sample in shot_samples[1:]:
        anchor = groups[-1][0]
        elapsed = sample[0] - anchor[0]
        if elapsed >= max_gap or (elapsed >= min_moment and distance(anchor[1], sample[1]) > change):
            groups.append([sample])
        else:
            groups[-1].append(sample)
    moments = []
    for index, group in enumerate(groups):
        m_start = start if index == 0 else group[0][0]
        m_end = end if index == len(groups) - 1 else groups[index + 1][0][0]
        middle = (m_start + m_end) / 2.0
        rep = min(group, key=lambda s: abs(s[0] - middle))
        moments.append({"start": m_start, "end": m_end, "t": rep[0], "fp": rep[1],
                        "jpg": rep[2] if len(rep) > 2 else None})
    return moments


_CHOICES_FILE = config.CACHE_DIR / "decode_choices.json"
_choice_lock = threading.Lock()


def _load_choices():
    try:
        return json.loads(_CHOICES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _remember_choice(signature, method):
    with _choice_lock:
        choices = _load_choices()
        choices[signature] = method
        try:
            _CHOICES_FILE.parent.mkdir(parents=True, exist_ok=True)
            _CHOICES_FILE.write_text(json.dumps(choices, indent=1), encoding="utf-8")
        except OSError:
            pass


def candidate_methods(duration, check_every, gop):
    all_intra = bool(gop and gop["key_ratio"] >= 0.5)
    sparse = bool(gop and gop["keyframe_gap"] and gop["keyframe_gap"] > max(2.5, 2.5 * check_every))
    if duration < 4 * check_every or not gop:
        return ["all"]
    if all_intra:
        return ["intra-drop", "seek", "all"]
    if sparse:
        return ["all"]
    # (jumping to frames is exact only for all-intra files, so it is not offered here)
    return ["key-drop", "keyframes", "all"]


def format_signature(stream, gop):
    kind = "intra" if gop and gop["key_ratio"] >= 0.5 else f"gop{(gop or {}).get('keyframe_gap')}"
    return f"{stream.get('codec')}|{stream.get('pix_fmt')}|{kind}"


def calibrate(path, methods, check_every, duration, fps, gop, seconds=20.0, log=print):
    """Time each method on the first seconds of one file; return them fastest first."""
    timings = []
    expected = max(2, int(min(duration, seconds) / max(check_every, 0.1)) // 2)
    for method in methods:
        started = time.time()
        try:
            got = read_samples(path, method, check_every, duration, fps, gop, limit=seconds)
            if len(got) < expected:
                raise RuntimeError(f"only {len(got)} frames")
            timings.append((time.time() - started, method))
        except Exception:
            continue
    timings.sort()
    if timings:
        log("  reading-method test: " + ", ".join(f"{m} {t:.1f}s" for t, m in timings))
    return [m for _, m in timings]


def plan_video(path, duration, params, hwaccel="auto", proc_holder=None, cancelled=lambda: False, log=print,
               jpeg_dir=None, jpeg_width=768, quick_cuts=True):
    """Read the video once, find shots and moments. With jpeg_dir, the frames are also saved
    as medium-size JPEGs during the same read."""
    check_every = float(params["check_every"])
    started = time.time()
    offset = start_time_of(path)
    gop = probe_gop(path)
    stream = video_stream_info(path)
    fps = stream["fps"]
    methods = candidate_methods(duration, check_every, gop)
    signature = format_signature(stream, gop)
    remembered = _load_choices().get(signature)
    if remembered in methods:
        methods = [remembered] + [m for m in methods if m != remembered]
    elif len(methods) > 1 and duration >= 45:
        ranked = calibrate(path, methods, check_every, duration, fps, gop, log=log)
        if ranked:
            _remember_choice(signature, ranked[0])
            methods = ranked + [m for m in methods if m not in ranked]
    use_gpu = hwaccel == "cuda" or (hwaccel == "auto" and not _GPU_STATE["broken"]
                                     and gpu_can_decode(stream["codec"], stream["pix_fmt"]))
    samples, used_hw, mode, notes = [], "none", methods[0], []
    for candidate in methods:
        hw_options = (["cuda", "none"] if use_gpu and candidate in ("keyframes", "all") else ["none"])
        for hw in hw_options:
            if jpeg_dir and Path(jpeg_dir).exists():
                shutil.rmtree(jpeg_dir, ignore_errors=True)
            try:
                samples = read_samples(path, candidate, check_every, duration, fps, gop, hw,
                                       jpeg_dir, jpeg_width, None, proc_holder, cancelled)
                expected = max(1, int(duration / max(check_every, 0.1)) // 3)
                if candidate in ("intra-drop", "seek", "key-drop") and len(samples) < expected:
                    raise RuntimeError(f"{candidate} gave only {len(samples)} frames")
                if candidate == "keyframes" and len(samples) < 2 and duration > 4 * check_every:
                    raise RuntimeError("too few keyframes")
                mode, used_hw = candidate, hw
                break
            except Cancelled:
                raise
            except Exception as error:
                text = str(error)
                if hw == "cuda":
                    if any(k in text for k in ("Could not dynamically load CUDA", "Device creation failed",
                                               "No device available", "cuInit", "CUDA_ERROR_NO_DEVICE")):
                        _GPU_STATE["broken"] = True
                        log("  GPU video decoding is not available on this PC; using the CPU from now on")
                    continue
                notes.append(f"{candidate}: {text.strip()[-120:]}")
                samples = []
        if samples:
            break
    if not samples and duration > 0:
        raise RuntimeError("could not read frames: " + " | ".join(notes)[-400:])
    samples = sorted(((t - offset, fp, jpg) for t, fp, jpg in samples), key=lambda s: s[0])
    coarse_seconds = time.time() - started

    def refine(t0, t1):
        if cancelled():
            raise Cancelled()
        return refine_cut(path, t0, t1, offset, "none")

    cut_stats = {}
    shots = find_shots(samples, duration, refine, workers=max(2, min(6, (os.cpu_count() or 4) // 2)),
                       min_jump=float(params.get("min_cut", CUT_DISTANCE * 0.75)), stats=cut_stats)
    plan = []
    for s_start, s_end in shots:
        inside = [s for s in samples if s_start <= s[0] < s_end]
        plan.append({
            "start": s_start, "end": s_end,
            "moments": group_moments(inside, s_start, s_end, float(params["change"]),
                                     float(params["max_gap"]), float(params.get("min_moment", 0.0))),
        })
    # Frame budget: merge the most alike neighbouring moments until within budget.
    per_minute = float(params.get("per_minute") or 0)
    merged = 0
    if per_minute > 0:
        budget = max(len(plan), int(np.ceil(duration / 60.0 * per_minute)))
        total = sum(len(s["moments"]) for s in plan)
        while total > budget:
            best = None
            for si, shot in enumerate(plan):
                ms = shot["moments"]
                for mi in range(len(ms) - 1):
                    a, b = ms[mi], ms[mi + 1]
                    d = distance(a["fp"], b["fp"]) if a["fp"] is not None and b["fp"] is not None else 1.0
                    if best is None or d < best[0]:
                        best = (d, si, mi)
            if best is None:
                break
            _, si, mi = best
            ms = plan[si]["moments"]
            a, b = ms[mi], ms[mi + 1]
            start, end = a["start"], b["end"]
            middle = (start + end) / 2.0
            keep = a if abs(a["t"] - middle) <= abs(b["t"] - middle) else b
            ms[mi:mi + 2] = [{"start": start, "end": end, "t": keep["t"], "fp": keep["fp"], "jpg": keep.get("jpg")}]
            total -= 1
            merged += 1
    # Reuse descriptions for moments that look like one seen earlier in this video.
    seen = []
    reused = 0
    for shot in plan:
        for moment in shot["moments"]:
            moment["reuse_of"] = None
            if moment["fp"] is None:
                continue
            for key, fp in seen:
                if distance(fp, moment["fp"]) < REUSE_DISTANCE:
                    moment["reuse_of"] = key
                    reused += 1
                    break
            else:
                seen.append(((shot["start"], moment["t"]), moment["fp"]))
    moments_total = sum(len(s["moments"]) for s in plan)
    info = {
        "mode": mode, "decode": used_hw, "gop": gop, "format": signature, "fallbacks": notes, "samples": len(samples), "shots": len(plan),
        "moments": moments_total, "reused": reused, "merged_for_budget": merged, "ai_frames": moments_total - reused,
        "coarse_seconds": round(coarse_seconds, 2), "total_seconds": round(time.time() - started, 2),
        **cut_stats,
        "params": params,
    }
    return plan, info


# --------------------------------------------------------------------- write to DB

def sample_asset(conn, asset, path, settings, proc_holder=None, cancelled=lambda: False, log=print):
    """Plan, extract frames and store shots/frames for one asset."""
    params = config.sampling_params(settings)
    duration = float(asset["duration_seconds"] or 0.0)
    frame_dir = config.FRAMES_DIR / str(asset["id"])
    staging = frame_dir / "_read"
    width = int(settings.get("frame_width", 768))
    try:
        plan, info = plan_video(path, duration, params, settings.get("hwaccel", "auto"),
                                proc_holder, cancelled, log, jpeg_dir=staging, jpeg_width=width,
                                quick_cuts=settings.get("preset") != "detailed")
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    conn.execute("DELETE FROM shots WHERE asset_id = ?", (asset["id"],))
    index = 0
    key_to_frame = {}
    pending_reuse = []
    for shot in plan:
        cursor = conn.execute(
            """INSERT INTO shots (asset_id, start_seconds, end_seconds, classification, analysis_status,
               ai_analysis_status) VALUES (?, ?, ?, 'unclassified', 'sampled', 'pending')""",
            (asset["id"], round(shot["start"], 3), round(shot["end"], 3)),
        )
        shot_id = cursor.lastrowid
        for moment in shot["moments"]:
            if cancelled():
                conn.rollback()
                raise Cancelled()
            t = round(moment["t"], 3)
            out = frame_dir / f"f{index:05d}_{t:.2f}.jpg"
            if moment.get("jpg") and os.path.isfile(moment["jpg"]):
                os.replace(moment["jpg"], out)          # saved during the read: no second decode
                ok = True
            else:
                ok = extract_jpg(path, moment["t"], out, width)
            if not ok and moment["reuse_of"] is None:
                log(f"  could not extract frame at {t}s")
                continue
            cursor = conn.execute(
                """INSERT OR IGNORE INTO frame_analyses (shot_id, source_frame_index, timestamp_seconds,
                   thumbnail_path, moment_start, moment_end, ai_analysis_status)
                   VALUES (?, ?, ?, ?, ?, ?, 'pending')""",
                (shot_id, index, t, str(out) if ok else None, round(moment["start"], 3),
                 round(moment["end"], 3)),
            )
            if not cursor.lastrowid or cursor.rowcount == 0:
                continue
            if moment["fp"] is not None:
                conn.execute("INSERT OR REPLACE INTO frame_fingerprints (frame_id, fingerprint) VALUES (?, ?)",
                             (cursor.lastrowid, moment["fp"]))
            key_to_frame[(shot["start"], moment["t"])] = cursor.lastrowid
            if moment["reuse_of"] is not None:
                pending_reuse.append((cursor.lastrowid, moment["reuse_of"]))
            index += 1
    shutil.rmtree(staging, ignore_errors=True)
    for frame_id, key in pending_reuse:
        source = key_to_frame.get(key)
        if source:
            conn.execute("UPDATE frame_analyses SET reused_from = ? WHERE id = ?", (source, frame_id))
    try:
        merged = json.loads(asset["sampling_info"] or "{}")
    except (TypeError, ValueError):
        merged = {}
    merged.update(info)
    conn.execute("UPDATE assets SET sampling_info = ? WHERE id = ?",
                 (json.dumps(merged), asset["id"]))
    conn.commit()
    return info
