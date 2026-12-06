"""FolderX app paths and settings.

The app lives in 01_FolderX_Workspace/app and reuses the existing modules in
01_FolderX_Workspace/src. It uses its own database so the older test and
production databases are never touched.
"""
import json
import os
import shutil
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))    # running as the packaged FolderX.exe
if FROZEN:
    # Installed app: program files are read-only, everything the app writes goes to the user's folder.
    APP_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))   # ui/ and src/ live here
    SRC_DIR = APP_DIR / "src"
    WORKSPACE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "FolderX"
else:
    APP_DIR = Path(__file__).resolve().parents[1]
    WORKSPACE = APP_DIR.parent                  # 01_FolderX_Workspace
    SRC_DIR = WORKSPACE / "src"                 # existing FolderX modules (reused, never edited)
TOOLS_DIR = WORKSPACE / "tools"                 # FFmpeg, speech model and GPU libraries downloaded by Setup
DOWNLOADS_DIR = TOOLS_DIR / "downloads"
DATABASE_DIR = WORKSPACE / "database"
DEFAULT_DB = DATABASE_DIR / "folderx_library.db"
CACHE_DIR = WORKSPACE / "cache"
FRAMES_DIR = CACHE_DIR / "frames"
SETTINGS_FILE = WORKSPACE / "config" / "folderx_app_settings.json"
LOG_DIR = WORKSPACE / "logs"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mxf", ".mkv", ".avi", ".m4v", ".mts", ".m2ts", ".mpg",
    ".mpeg", ".wmv", ".webm", ".3gp", ".flv", ".ts", ".r3d", ".braw", ".insv",
}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".aif", ".aiff", ".ogg"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".avif", ".bmp", ".tif", ".tiff", ".gif"}

# Folders never scanned (FolderX's own output, caches, system folders).
SKIP_DIR_NAMES = {
    ".arkiv", "cache", "__pycache__", ".venv", "node_modules", "$recycle.bin",
    "system volume information", "00_manifest", "folderx_organized",
}

PRESETS = {
    # check_every: seconds between cheap checks
    # max_gap: longest stretch of footage that can share one AI description
    # change: how different a frame must look before it gets its own description
    # min_moment: shortest moment that gets its own description (handheld shake
    #             would otherwise split constantly)
    # per_minute: most AI frames per minute of footage (every shot still gets one)
    # min_cut: how big a picture jump must be to be checked as a real cut (decodes ~1 s of video);
    #          smaller changes just start a new moment
    "fast":     {"check_every": 2.0, "max_gap": 90.0, "change": 0.30, "min_moment": 8.0, "per_minute": 5,
                 "min_cut": 0.45},
    "balanced": {"check_every": 1.0, "max_gap": 45.0, "change": 0.22, "min_moment": 3.0, "per_minute": 10,
                 "min_cut": 0.40},
    "detailed": {"check_every": 0.5, "max_gap": 20.0, "change": 0.15, "min_moment": 1.5, "per_minute": 30,
                 "min_cut": 0.24},
}

DEFAULT_SETTINGS = {
    "db_path": str(DEFAULT_DB),
    "ollama_url": "http://localhost:11434",
    "vision_model": "qwen3-vl:4b-instruct",
    "reasoning_model": "qwen3-vl:4b-instruct",
    "embed_model": "bge-m3:latest",
    "preset": "balanced",
    "frame_width": 768,
    "hwaccel": "auto",           # auto | cuda | none
    "sample_workers": 2,
    "transcribe": "auto",        # auto | off
    "whisper_model": "large-v3-turbo",
    "transcribe_python": "",     # empty = auto-detect (Arkiv's environment)
    "num_ctx": 8192,
    "frames_per_call": 4,        # frames per vision call (grid image); 1 = old one-by-one
    "vision_parallel": 2,        # vision calls at once (needs OLLAMA_NUM_PARALLEL >= this)
    "panel_width": 640,          # pixels per frame inside the grid
    "shot_ai": False,            # True = extra reasoning call per shot (slow, older method)
    "frames_per_minute": 0,      # most AI frames per minute of footage; 0 = use the preset's number
    "measured_seconds_per_frame": 0,   # vision time per frame, saved by the speed test (for estimates)
    "sources": [],
    "organize_root": "",
    "organize_mode": "link",     # link | move
}


def _tool(name):
    exe = name + (".exe" if os.name == "nt" else "")
    own = TOOLS_DIR / "ffmpeg" / exe                # downloaded by Setup
    if own.is_file():
        return str(own)
    return shutil.which(name)


def ffmpeg_bin():
    return os.environ.get("FOLDERX_FFMPEG") or _tool("ffmpeg") or "ffmpeg"


def ffprobe_bin():
    return os.environ.get("FOLDERX_FFPROBE") or _tool("ffprobe") or "ffprobe"


def whisper_model_dir(name):
    """Speech model downloaded by Setup (None = let faster-whisper fetch it)."""
    folder = TOOLS_DIR / "whisper" / name
    return folder if (folder / "model.bin").is_file() else None


CUDA_DIR = TOOLS_DIR / "cuda"                   # NVIDIA libraries for speech on the graphics card


def load_settings():
    settings = dict(DEFAULT_SETTINGS)
    try:
        if SETTINGS_FILE.is_file():
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                settings.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
    except (OSError, json.JSONDecodeError):
        pass
    return settings


def save_settings(settings):
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: settings[k] for k in DEFAULT_SETTINGS if k in settings}
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, SETTINGS_FILE)


def sampling_params(settings):
    params = dict(PRESETS.get(settings.get("preset"), PRESETS["balanced"]))
    try:
        per_minute = float(settings.get("frames_per_minute") or 0)
    except (TypeError, ValueError):
        per_minute = 0.0
    if per_minute > 0:
        per_minute = min(per_minute, 600.0)            # at most 10 per second
        spacing = 60.0 / per_minute                    # seconds between AI frames at the maximum
        params["per_minute"] = per_minute
        # make the requested number reachable on busy footage
        params["check_every"] = min(params["check_every"], max(0.1, spacing))
        params["min_moment"] = min(params["min_moment"], spacing)
        params["max_gap"] = min(params["max_gap"], max(spacing * 6, 10.0))
    return params


def find_transcribe_python(settings):
    """Python that has faster-whisper. Default: Arkiv's own environment
    (used read-only, only to run a transcription helper)."""
    if FROZEN:
        helper = Path(sys.executable).with_name("folderx-helper" + (".exe" if os.name == "nt" else ""))
        return str(helper) if helper.is_file() else None
    configured = (settings.get("transcribe_python") or "").strip()
    if configured:
        return configured if Path(configured).is_file() else None
    own = WORKSPACE / ".venv-speech"           # made by app\setup_gpu_speech.bat (graphics-card speech)
    for candidate in (own / "Scripts" / "python.exe", own / "bin" / "python"):
        if candidate.is_file():
            return str(candidate)
    root = WORKSPACE.parent / "00_Original_Source" / "arkiv-main" / "arkiv-main" / ".venv"
    for candidate in (root / "Scripts" / "python.exe", root / "bin" / "python"):
        if candidate.is_file():
            return str(candidate)
    try:
        import faster_whisper  # noqa: F401
        return sys.executable
    except ImportError:
        return None
