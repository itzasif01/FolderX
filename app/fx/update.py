"""Updates for the installed app: check GitHub Releases, download the new installer, install, reopen.

Only the program is replaced. The library, settings, downloaded tools and Ollama models live
outside the program folder and stay as they are.
"""
import os
import re
import subprocess
import sys
import threading
import time

from . import config, setup
from .version import UPDATE_REPO, VERSION

INSTALLER_NAME = "FolderX_Setup.exe"
CHECK_EVERY = 6 * 3600

_lock = threading.Lock()
_info = {"checked": 0, "available": False, "version": None, "url": None, "size": 0, "notes": "", "error": None}


def _repo():
    return (os.environ.get("FOLDERX_UPDATE_REPO") or UPDATE_REPO or "").strip().strip("/")


def _version_tuple(text):
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:4]) or (0,)


def enabled():
    return config.FROZEN and sys.platform == "win32" and bool(_repo())


def check(force=False):
    """Ask GitHub for the newest release (at most every few hours unless forced)."""
    if not enabled():
        return dict(_info, enabled=False, current=VERSION)
    with _lock:
        fresh = time.time() - _info["checked"] < CHECK_EVERY
    if fresh and not force:
        return dict(_info, enabled=True, current=VERSION)
    try:
        release = setup._json(f"https://api.github.com/repos/{_repo()}/releases/latest", timeout=15,
                              headers={"Accept": "application/vnd.github+json"})
        latest = (release.get("tag_name") or "").lstrip("vV")
        asset = next((a for a in release.get("assets", []) if a.get("name") == INSTALLER_NAME), None)
        with _lock:
            _info.update(checked=time.time(), error=None, version=latest,
                         available=bool(asset) and _version_tuple(latest) > _version_tuple(VERSION),
                         url=(asset or {}).get("browser_download_url"), size=int((asset or {}).get("size") or 0),
                         notes=(release.get("body") or "")[:1500])
    except Exception as error:
        with _lock:
            _info.update(checked=time.time(), error=str(error)[:200])
    return dict(_info, enabled=True, current=VERSION)


def start_check_in_background():
    if enabled():
        threading.Thread(target=check, daemon=True).start()


def install(on_ready_to_quit):
    """Download the installer (progress shows as component 'update'), then run it silently.
    The installer closes FolderX, replaces the program and opens the new version."""
    info = check()
    if not info.get("available") or not info.get("url"):
        raise RuntimeError("no update available")

    def work(cancel_event):
        target = config.DOWNLOADS_DIR / f"FolderX_Setup_{info['version']}.exe"
        setup.download(info["url"], target, "update", cancel_event, expected=info.get("size") or 0)
        setup._set("update", status="installing", message="Installing the update...")
        log_file = config.LOG_DIR / "update.log"
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([str(target), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS",
                          f"/LOG={log_file}"], close_fds=True)
        time.sleep(1.5)
        on_ready_to_quit()

    return setup._run_install("update", work)


def status():
    info = dict(_info, enabled=enabled(), current=VERSION)
    with setup._lock:
        info["progress"] = dict(setup._state.get("update") or {})
    return info
