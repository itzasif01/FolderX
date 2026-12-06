"""Speech-to-text worker. Runs in a Python that has faster-whisper (by default
Arkiv's environment, which is only used, never changed).

Usage: whisper_helper.py MODEL [auto|cuda|cpu]
Protocol: one JSON request per stdin line {"path": ..., "duration": ...};
replies are JSON lines: {"progress": 0.4} ... then {"done": true, ...} or {"error": ...}.
"""
import json
import os
import sys
import time


def _add_nvidia_dlls():
    """Windows: CUDA libraries installed with pip (nvidia-cublas-cu12, nvidia-cudnn-cu12) live in
    site-packages/nvidia/*/bin. Make them findable before faster-whisper loads."""
    own = os.environ.get("FOLDERX_CUDA_DIR")      # DLLs downloaded by FolderX Setup
    if own and os.path.isdir(own) and any(f.lower().endswith(".dll") for f in os.listdir(own)):
        os.environ["PATH"] = own + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            try:
                os.add_dll_directory(own)
            except OSError:
                pass
    for base in sys.path:
        nvidia = os.path.join(base, "nvidia")
        if not os.path.isdir(nvidia):
            continue
        for name in os.listdir(nvidia):
            for sub in ("bin", "lib"):
                folder = os.path.join(nvidia, name, sub)
                if os.path.isdir(folder):
                    os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
                    if hasattr(os, "add_dll_directory"):
                        try:
                            os.add_dll_directory(folder)
                        except OSError:
                            pass


_add_nvidia_dlls()


QUIET = {"on": False}


def read_audio(path):
    """16 kHz mono float32 audio via FFmpeg. Avoids PyAV, whose newer versions break faster-whisper's
    own file reading ('metadata_errors'), and handles every camera format FFmpeg can read."""
    import subprocess
    import numpy as np
    ffmpeg = os.environ.get("FOLDERX_FFMPEG") or "ffmpeg"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0", "-vn",
                          "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         capture_output=True, creationflags=flags)
    if out.returncode != 0 and not out.stdout:
        raise RuntimeError("could not read audio: " + out.stderr.decode("utf-8", "replace")[-200:])
    return np.frombuffer(out.stdout, dtype=np.float32)


def emit(obj):
    if QUIET["on"]:
        return
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _works(model):
    """Loading can succeed even when CUDA libraries (cuBLAS/cuDNN) are missing;
    the error only appears when audio is processed. Test with 1 s of silence."""
    import numpy as np
    segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), beam_size=1, vad_filter=False)
    list(segments)


def load_model(name, device="auto"):
    from faster_whisper import WhisperModel
    options = [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")]
    if device == "cpu":
        options = [("cpu", "int8")]
    elif device == "cuda":
        options = options[:2]
    errors = []
    gpu_broken = False
    for dev, compute in options:
        if dev == "cuda" and gpu_broken:
            continue          # a missing CUDA library won't appear on a second try; trying again can freeze
        emit({"status": f"loading on {dev} ({compute})"})
        try:
            model = WhisperModel(name, device=dev, compute_type=compute)
            _works(model)
            return model, dev, errors
        except Exception as error:  # no CUDA / missing CUDA libraries / not enough memory
            text = str(error)
            errors.append(f"{dev}/{compute}: {text[:160]}")
            if dev == "cuda" and any(w in text.lower() for w in ("dll", "cublas", "cudnn", "library", "cuda driver")):
                gpu_broken = True
    raise RuntimeError("; ".join(errors))


def selftest(model_name):
    """Used by setup_gpu_speech.bat: can this environment run speech on the graphics card?"""
    import numpy as np
    QUIET["on"] = True
    print(f"Loading {model_name} on the graphics card...", flush=True)
    try:
        model, used, errors = load_model(model_name, "cuda")
    except Exception as error:
        print("FAILED: speech can't use the graphics card.\n" + str(error)[:800])
        return 1
    rng = np.random.default_rng(0)
    audio = (rng.standard_normal(16000 * 60) * 0.01).astype(np.float32)   # 60 s of quiet noise
    started = time.time()
    segments, _ = model.transcribe(audio, beam_size=1, vad_filter=False)
    list(segments)
    seconds = time.time() - started
    print(f"OK: speech runs on the graphics card. 60 s of audio took {seconds:.1f} s "
          f"({60 / max(seconds, 0.01):.0f}x faster than real time).")
    return 0


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        sys.exit(selftest(sys.argv[2] if len(sys.argv) > 2 else "large-v3-turbo"))
    model_name = sys.argv[1] if len(sys.argv) > 1 else "large-v3-turbo"
    device = sys.argv[2] if len(sys.argv) > 2 else "auto"
    try:
        model, used, errors = load_model(model_name, device)
    except Exception as error:
        emit({"fatal": f"could not load whisper model '{model_name}': {error}"})
        return
    emit({"ready": True, "device": used, "model": model_name, "gpu_problem": errors[0] if errors else None})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            duration = float(request.get("duration") or 0)
            audio = read_audio(request["path"])
            if audio.size < 1600:          # under 0.1 s of sound: nothing to transcribe
                emit({"done": True, "language": None, "language_probability": 0, "segments": []})
                continue
            segments, info = model.transcribe(
                audio, vad_filter=True, beam_size=1,
                condition_on_previous_text=False,
            )
            out = []
            for segment in segments:
                text = (segment.text or "").strip()
                if text:
                    out.append({"start": round(segment.start, 2), "end": round(segment.end, 2), "text": text})
                if duration > 0:
                    emit({"progress": round(min(1.0, segment.end / duration), 3)})
            emit({"done": True, "language": info.language,
                  "language_probability": round(info.language_probability, 3), "segments": out})
        except Exception as error:
            emit({"error": str(error)[:500]})


if __name__ == "__main__":
    main()
