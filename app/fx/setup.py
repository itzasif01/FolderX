"""First-run setup: everything FolderX needs besides itself, downloaded on request with progress.

Components
- FFmpeg            reads every video, audio and image format (tools/ffmpeg)
- Ollama            runs the AI models on this PC (its own installer)
- AI models         pulled through Ollama (vision models + the search model)
- Speech model      faster-whisper large-v3-turbo (tools/whisper)
- Speech GPU libs   NVIDIA CUDA libraries so speech runs on the graphics card (tools/cuda)

Nothing is installed without the user pressing Install. Downloads resume if interrupted.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import config

GB = 1024 ** 3
OLLAMA_URL = "http://localhost:11434"
USER_AGENT = "FolderX-Setup/1.0"

FFMPEG_URLS = [
    "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
]
OLLAMA_SETUP_URL = "https://ollama.com/download/OllamaSetup.exe"
WHISPER_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"     # what faster-whisper uses for large-v3-turbo
WHISPER_NAME = "large-v3-turbo"
CUDA_WHEELS = [("nvidia-cublas-cu12", None), ("nvidia-cudnn-cu12", "9")]   # (package, major version)

DEFAULT_MODEL = "qwen3-vl:4b-instruct"
SEARCH_MODEL = "bge-m3:latest"

# Model list shown in the app. Sizes are refreshed from the Ollama registry when online.
MODELS = [
    {"name": "qwen3-vl:4b-instruct", "label": "Qwen3-VL 4B", "role": "vision", "size": 3.3 * GB,
     "note": "Recommended. Fast and accurate; good on 8 GB+ graphics cards."},
    {"name": "qwen3-vl:2b-instruct", "label": "Qwen3-VL 2B", "role": "vision", "size": 1.9 * GB,
     "note": "Fastest. For smaller graphics cards; less detail."},
    {"name": "qwen3-vl:8b-instruct", "label": "Qwen3-VL 8B", "role": "vision", "size": 6.2 * GB,
     "note": "More detail, about twice as slow. 12 GB+ graphics cards."},
    {"name": "qwen2.5vl:7b", "label": "Qwen2.5-VL 7B", "role": "vision", "size": 6.0 * GB,
     "note": "Older model, solid but slower than Qwen3-VL."},
    {"name": "gemma3:4b", "label": "Gemma 3 4B", "role": "vision", "size": 3.3 * GB,
     "note": "Google's model. An alternative if Qwen gives odd results."},
    {"name": SEARCH_MODEL, "label": "BGE-M3 search", "role": "search", "size": 1.2 * GB,
     "note": "Required for search. Turns descriptions into searchable vectors."},
]

_lock = threading.Lock()
_state = {}          # id -> {status, done, total, message}
_cancel = {}         # id -> threading.Event
_sizes = {}          # model name -> bytes (live)


# ----------------------------------------------------------------------------- helpers

def _set(component, **values):
    with _lock:
        _state.setdefault(component, {"status": "idle", "done": 0, "total": 0, "message": ""}).update(values)


def _request(url, method="GET", headers=None, data=None):
    headers = dict(headers or {})
    headers.setdefault("User-Agent", USER_AGENT)
    return urllib.request.Request(url, method=method, headers=headers, data=data)


def _json(url, timeout=15, headers=None):
    with urllib.request.urlopen(_request(url, headers=headers), timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _remote_size(url):
    try:
        with urllib.request.urlopen(_request(url, "HEAD"), timeout=15) as response:
            return int(response.headers.get("Content-Length") or 0)
    except Exception:
        return 0


def download(url, target, component, cancel, expected=0):
    """Download with progress; resumes a .part file left by an earlier attempt."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    try:
        response = urllib.request.urlopen(_request(url, headers=headers), timeout=60)
    except urllib.error.HTTPError as error:
        if error.code == 416:          # already complete
            part.replace(target)
            return target
        raise
    with response:
        if have and response.status != 206:
            have = 0                   # server ignored the resume request: start over
        length = int(response.headers.get("Content-Length") or 0)
        total = (have + length) if length else expected
        _set(component, done=have, total=total)
        with open(part, "ab" if have else "wb") as out:
            done = have
            last = 0.0
            while True:
                if cancel.is_set():
                    raise InterruptedError("cancelled")
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if time.time() - last > 0.25:
                    _set(component, done=done, total=max(total, done))
                    last = time.time()
    if total and part.stat().st_size < total:
        raise IOError("download incomplete; press Install again to resume")
    part.replace(target)
    _set(component, done=total or target.stat().st_size, total=total or target.stat().st_size)
    return target


def _run_install(component, work):
    """Run an install step in the background; the UI polls status()."""
    with _lock:
        if (_state.get(component) or {}).get("status") in ("downloading", "installing"):
            return False
        _cancel[component] = threading.Event()
    _set(component, status="downloading", done=0, total=0, message="Starting...")

    def runner():
        try:
            work(_cancel[component])
            _set(component, status="done", message="Installed")
        except InterruptedError:
            _set(component, status="idle", message="Cancelled", done=0, total=0)
        except Exception as error:
            _set(component, status="error", message=str(error)[:300])

    threading.Thread(target=runner, daemon=True).start()
    return True


def cancel(component):
    event = _cancel.get(component)
    if event:
        event.set()


# ----------------------------------------------------------------------------- FFmpeg

def ffmpeg_ready():
    path = config.ffmpeg_bin()
    return bool(shutil.which(path) or Path(path).is_file()) and bool(
        shutil.which(config.ffprobe_bin()) or Path(config.ffprobe_bin()).is_file())


def _install_ffmpeg(cancel_event):
    last_error = None
    for url in FFMPEG_URLS:
        try:
            archive = download(url, config.DOWNLOADS_DIR / Path(url).name, "ffmpeg", cancel_event)
            break
        except InterruptedError:
            raise
        except Exception as error:
            last_error = error
    else:
        raise RuntimeError(f"could not download FFmpeg: {last_error}")
    _set("ffmpeg", status="installing", message="Unpacking...")
    out = config.TOOLS_DIR / "ffmpeg"
    out.mkdir(parents=True, exist_ok=True)
    wanted = {"ffmpeg.exe", "ffprobe.exe"}
    with zipfile.ZipFile(archive) as zf:
        for item in zf.infolist():
            name = Path(item.filename).name.lower()
            if name in wanted:
                with zf.open(item) as src, open(out / name, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                wanted.discard(name)
    if wanted:
        raise RuntimeError("FFmpeg archive did not contain " + ", ".join(sorted(wanted)))
    archive.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- Ollama

def ollama_running():
    try:
        _json(OLLAMA_URL + "/api/tags", timeout=3)
        return True
    except Exception:
        return False


def _ollama_exe_candidates():
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return [local / "Programs" / "Ollama" / "ollama app.exe", local / "Programs" / "Ollama" / "ollama.exe",
            Path(os.environ.get("ProgramFiles") or "C:/Program Files") / "Ollama" / "ollama app.exe"]


def ollama_installed():
    return ollama_running() or any(p.is_file() for p in _ollama_exe_candidates()) or bool(shutil.which("ollama"))


def start_ollama(wait=40):
    """Start Ollama if it is installed but not running."""
    if ollama_running():
        return True
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for exe in _ollama_exe_candidates():
        if exe.is_file():
            subprocess.Popen([str(exe)] if exe.name == "ollama app.exe" else [str(exe), "serve"],
                             creationflags=flags, close_fds=True)
            break
    else:
        if shutil.which("ollama"):
            subprocess.Popen(["ollama", "serve"], creationflags=flags, close_fds=True)
        else:
            return False
    for _ in range(wait):
        if ollama_running():
            return True
        time.sleep(1)
    return False


def _install_ollama(cancel_event):
    if sys.platform != "win32":
        raise RuntimeError("install Ollama from https://ollama.com/download, then press Check again")
    setup = download(OLLAMA_SETUP_URL, config.DOWNLOADS_DIR / "OllamaSetup.exe", "ollama", cancel_event)
    _set("ollama", status="installing", message="Installing Ollama (a few minutes)...")
    # Ollama's own installer; /SILENT shows only its progress bar. Installs for this user, no admin needed.
    result = subprocess.run([str(setup), "/SILENT", "/NORESTART", "/SUPPRESSMSGBOXES"], timeout=1800)
    if result.returncode != 0:
        raise RuntimeError(f"Ollama installer stopped (code {result.returncode})")
    _set("ollama", message="Starting Ollama...")
    if not start_ollama(wait=60):
        raise RuntimeError("Ollama installed but did not start; open Ollama from the Start menu")
    setup.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- models

def installed_models():
    try:
        return sorted(m.get("name") for m in _json(OLLAMA_URL + "/api/tags", timeout=5).get("models", []))
    except Exception:
        return []


def _has_model(name, installed):
    names = set(installed)
    return name in names or (":" not in name and name + ":latest" in names) or \
        (name.endswith(":latest") and name[:-7] in names)


def refresh_sizes():
    """Exact download sizes from the Ollama registry (falls back to the numbers above)."""
    def lookup(model):
        repo, _, tag = model["name"].partition(":")
        repo = repo if "/" in repo else "library/" + repo
        try:
            manifest = _json(f"https://registry.ollama.ai/v2/{repo}/manifests/{tag or 'latest'}", timeout=10,
                             headers={"Accept": "application/vnd.docker.distribution.manifest.v2+json"})
            total = sum(int(layer.get("size") or 0) for layer in manifest.get("layers", []))
            if total > 0:
                _sizes[model["name"]] = total
        except Exception:
            pass
    threads = [threading.Thread(target=lookup, args=(m,), daemon=True) for m in MODELS]
    for t in threads:
        t.start()


def _pull(name, cancel_event):
    component = "model:" + name
    if not ollama_running() and not start_ollama():
        raise RuntimeError("Ollama is not running; install or start Ollama first")
    body = json.dumps({"model": name, "stream": True}).encode("utf-8")
    request = _request(OLLAMA_URL + "/api/pull", "POST", {"Content-Type": "application/json"}, body)
    layers = {}
    with urllib.request.urlopen(request, timeout=3600) as response:
        for raw in response:
            if cancel_event.is_set():
                raise InterruptedError("cancelled")      # Ollama keeps the partial download for next time
            try:
                message = json.loads(raw.decode("utf-8"))
            except ValueError:
                continue
            if message.get("error"):
                raise RuntimeError(message["error"])
            if message.get("digest") and message.get("total"):
                layers[message["digest"]] = (int(message.get("completed") or 0), int(message["total"]))
                done = sum(c for c, _ in layers.values())
                total = sum(t for _, t in layers.values())
                _set(component, status="downloading", done=done, total=max(total, _sizes.get(name, 0)),
                     message="Downloading")
            elif message.get("status"):
                _set(component, message=message["status"].capitalize()[:60])
    if not _has_model(name, installed_models()):
        raise RuntimeError("download finished but the model is not listed by Ollama")


def install_model(name):
    if not any(m["name"] == name for m in MODELS) and not re.fullmatch(r"[\w.\-/]+(:[\w.\-]+)?", name or ""):
        raise ValueError("unknown model name")
    return _run_install("model:" + name, lambda c: _pull(name, c))


# ----------------------------------------------------------------------------- speech

def speech_model_ready():
    if config.whisper_model_dir(WHISPER_NAME) is not None:
        return True
    # developer copy: an existing speech environment (setup_gpu_speech.bat / Arkiv) downloads its own model
    return not config.FROZEN and bool(config.find_transcribe_python(config.load_settings()))


def _whisper_files():
    info = _json(f"https://huggingface.co/api/models/{WHISPER_REPO}?blobs=true", timeout=20)
    files = [(s["rfilename"], int(s.get("size") or 0)) for s in info.get("siblings", [])
             if not s["rfilename"].startswith(".") and s["rfilename"] != "README.md"]
    if not any(name == "model.bin" for name, _ in files):
        raise RuntimeError("speech model files not found")
    return files


def _install_speech(cancel_event):
    files = _whisper_files()
    total = sum(size for _, size in files)
    target = config.TOOLS_DIR / "whisper" / (WHISPER_NAME + ".partial")
    done = 0
    for name, size in sorted(files, key=lambda f: f[1]):       # small files first, model.bin last
        path = target / name
        if not (path.is_file() and size and path.stat().st_size == size):
            download_part(f"https://huggingface.co/{WHISPER_REPO}/resolve/main/{name}", path,
                          "speech", done, total, cancel_event)
        done += size
        _set("speech", done=done, total=total)
    final = config.TOOLS_DIR / "whisper" / WHISPER_NAME
    if final.exists():
        shutil.rmtree(final, ignore_errors=True)
    target.rename(final)


def download_part(url, path, component, offset, total, cancel_event):
    """download() one file, shown as part of a bigger total (a download made of several files)."""
    tracker = component + "-file"
    with _lock:
        _state.pop(tracker, None)
    finished = threading.Event()

    def watch():
        while not finished.is_set():
            part = int((_state.get(tracker) or {}).get("done") or 0)
            _set(component, done=offset + part, total=total)
            finished.wait(0.3)
    threading.Thread(target=watch, daemon=True).start()
    try:
        download(url, path, tracker, cancel_event)
    finally:
        finished.set()


def nvidia_gpu():
    if sys.platform != "win32":
        return False
    if shutil.which("nvidia-smi"):
        return True
    return Path(os.environ.get("SystemRoot", "C:/Windows"), "System32", "nvidia-smi.exe").is_file()


def speech_gpu_ready():
    if not config.FROZEN and (config.WORKSPACE / ".venv-speech").is_dir():
        return True           # developer copy: set up by setup_gpu_speech.bat
    folder = config.CUDA_DIR
    return folder.is_dir() and any(f.name.lower().startswith("cublas64") for f in folder.iterdir()) and \
        any(f.name.lower().startswith("cudnn") for f in folder.iterdir())


def _wheel_for(package, major):
    data = _json(f"https://pypi.org/pypi/{package}/json", timeout=20)
    releases = data.get("releases", {})

    def version_key(v):
        return [int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v)]
    for version in sorted(releases, key=version_key, reverse=True):
        if major and not version.startswith(major + "."):
            continue
        if re.search(r"(a|b|rc|dev)\d*$", version):
            continue
        for file in releases[version]:
            if file.get("packagetype") == "bdist_wheel" and "win_amd64" in file.get("filename", ""):
                return file["url"], int(file.get("size") or 0), file["filename"]
    raise RuntimeError(f"no Windows download found for {package}")


def speech_gpu_size():
    try:
        return sum(_wheel_for(p, m)[1] for p, m in CUDA_WHEELS)
    except Exception:
        return int(1.3 * GB)


def _install_speech_gpu(cancel_event):
    wheels = [_wheel_for(p, m) for p, m in CUDA_WHEELS]
    total = sum(size for _, size, _ in wheels)
    done = 0
    out = config.CUDA_DIR
    out.mkdir(parents=True, exist_ok=True)
    for url, size, filename in wheels:
        path = config.DOWNLOADS_DIR / filename
        if not (path.is_file() and path.stat().st_size == size):
            download_part(url, path, "speech_gpu", done, total, cancel_event)
        done += size
        _set("speech_gpu", status="installing", done=done, total=total, message="Unpacking...")
        with zipfile.ZipFile(path) as zf:          # a wheel is a zip: take only the DLLs
            for item in zf.infolist():
                if item.filename.lower().endswith(".dll"):
                    with zf.open(item) as src, open(out / Path(item.filename).name, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        path.unlink(missing_ok=True)
        _set("speech_gpu", status="downloading", message="Downloading")
    # the speech helper will try the graphics card again
    try:
        (config.CACHE_DIR / "speech_device.json").unlink()
    except OSError:
        pass


# ----------------------------------------------------------------------------- public API

_static_sizes = {}


def _cached(key, compute):
    if key not in _static_sizes:
        _static_sizes[key] = None

        def run():
            _static_sizes[key] = compute()
        threading.Thread(target=run, daemon=True).start()
    return _static_sizes.get(key) or 0


def status():
    """Everything the Setup screen shows."""
    running = ollama_running()
    installed = installed_models() if running else []
    with _lock:
        state = {k: dict(v) for k, v in _state.items()}

    def entry(component, ready, size, **extra):
        s = state.get(component, {"status": "idle", "done": 0, "total": 0, "message": ""})
        if ready and s.get("status") not in ("downloading", "installing"):
            s = dict(s, status="installed")
        return dict(id=component, size=int(size or 0), **s, **extra)

    tools = [
        entry("ffmpeg", ffmpeg_ready(), _cached("ffmpeg", lambda: _remote_size(FFMPEG_URLS[0])) or 100 * 1024 ** 2,
              label="FFmpeg", note="Reads every video, audio and image format.", required=True),
        entry("ollama", running or ollama_installed(),
              _cached("ollama", lambda: _remote_size(OLLAMA_SETUP_URL)) or 1.0 * GB,
              label="Ollama", required=True,
              note="Runs the AI models on this PC." + ("" if running or not ollama_installed()
                                                       else " Installed but not running: press Start.")),
        entry("speech", speech_model_ready(), 1.6 * GB, label="Speech model",
              note="Turns talking into searchable text (Whisper large-v3-turbo).", required=False),
    ]
    if nvidia_gpu():
        tools.append(entry("speech_gpu", speech_gpu_ready(), _cached("speech_gpu", speech_gpu_size),
                           label="Speech on graphics card",
                           note="NVIDIA libraries that make speech about 5x faster.", required=False))
    models = [entry("model:" + m["name"], _has_model(m["name"], installed), _sizes.get(m["name"], m["size"]),
                    name=m["name"], label=m["label"], note=m["note"], role=m["role"],
                    required=m["name"] in (DEFAULT_MODEL, SEARCH_MODEL))
              for m in MODELS]
    # models the user pulled themselves also count
    extra = [n for n in installed if not any(_has_model(m["name"], [n]) for m in MODELS)]
    ready = all(t["status"] == "installed" for t in tools if t["required"]) and running and \
        _has_model(SEARCH_MODEL, installed) and any(m["status"] == "installed" and m["role"] == "vision" for m in models)
    return {"tools": tools, "models": models, "other_models": extra, "ollama_running": running, "ready": ready}


def install(component):
    if component == "ffmpeg":
        return _run_install("ffmpeg", _install_ffmpeg)
    if component == "ollama":
        if ollama_installed() and not ollama_running():
            def start(_cancel):
                if not start_ollama():
                    raise RuntimeError("could not start Ollama; open it from the Start menu")
            return _run_install("ollama", start)
        return _run_install("ollama", _install_ollama)
    if component == "speech":
        return _run_install("speech", _install_speech)
    if component == "speech_gpu":
        return _run_install("speech_gpu", _install_speech_gpu)
    if component.startswith("model:"):
        return install_model(component[6:])
    raise ValueError("unknown component")
