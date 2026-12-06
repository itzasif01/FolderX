"""Local web UI + API for FolderX. Listens on 127.0.0.1 only."""
import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import analyze, config, db, organize, pipeline, search, setup, update

UI_DIR = config.APP_DIR / "ui"
TOKEN = secrets.token_urlsafe(24)
JOB = pipeline.Job()
SETTINGS = config.load_settings()
SETTINGS_LOCK = threading.Lock()
EDITABLE = {"vision_model", "reasoning_model", "embed_model", "preset", "frame_width", "hwaccel",
            "sample_workers", "transcribe", "whisper_model", "transcribe_python", "ollama_url",
            "sources", "organize_root", "organize_mode", "num_ctx", "frames_per_call",
            "vision_parallel", "panel_width", "shot_ai", "frames_per_minute"}


def _settings():
    with SETTINGS_LOCK:
        return dict(SETTINGS)


def _update_settings(changes):
    with SETTINGS_LOCK:
        for key, value in changes.items():
            if key in EDITABLE:
                SETTINGS[key] = value
        config.save_settings(SETTINGS)
        return dict(SETTINGS)


def _conn():
    settings = _settings()
    db.ensure_schema(settings["db_path"])
    return db.connect(settings["db_path"], check_same_thread=False), settings


PICKER = None     # set by the desktop window: native folder dialog
QUITTER = lambda: os._exit(0)   # replaced by the desktop window: close it and quit (used by updates)


def pick_folder():
    if PICKER:
        try:
            path = PICKER()
            return os.path.normpath(path) if path else ""
        except Exception:
            return ""
    code = ("import tkinter as tk, tkinter.filedialog as fd\n"
            "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
            "print(fd.askdirectory(title='Choose a footage folder') or '')\n")
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        path = (out.stdout or "").strip()
        return os.path.normpath(path) if path else ""
    except Exception:
        return ""


def suggest_organize_root(sources):
    if not sources:
        return ""
    first = os.path.abspath(sources[0]).rstrip("\\/")
    return first + " - Organized"     # next to the footage folder, same drive


def open_in_explorer(path):
    if sys.platform.startswith("win"):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


class Handler(BaseHTTPRequestHandler):
    server_version = "FolderX"

    def log_message(self, fmt, *args):
        pass

    # ------------------------------------------------------------ helpers
    def _send(self, code, body, content_type="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self._write(code, body, content_type, extra)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass        # the browser closed the request first (refresh, closed tab): nothing to do

    def _write(self, code, body, content_type, extra):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2 * 1024 * 1024:
            raise ValueError("request too large")
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode("utf-8") or "{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    def _authorized(self):
        return secrets.compare_digest(self.headers.get("X-FolderX-Token", ""), TOKEN)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost")

    # ------------------------------------------------------------ GET
    def do_GET(self):
        path = urlparse(self.path).path
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        try:
            if path in ("/", "/index.html"):
                html = (UI_DIR / "index.html").read_text(encoding="utf-8").replace("__FOLDERX_TOKEN__", TOKEN)
                return self._send(200, html, "text/html; charset=utf-8",
                                  {"Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; "
                                   "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"})
            if path.startswith("/ui/"):
                file = (UI_DIR / path[4:]).resolve()
                if UI_DIR.resolve() in file.parents and file.is_file():
                    return self._send(200, file.read_bytes(), mimetypes.guess_type(str(file))[0] or "application/octet-stream")
                return self._send(404, {"error": "not found"})
            if not self._authorized():
                return self._send(403, {"error": "forbidden"})
            if path == "/api/setup":
                return self._send(200, setup.status())
            if path == "/api/update":
                return self._send(200, update.status())
            if path == "/api/state":
                return self._send(200, self.state())
            if path == "/api/job":
                return self._send(200, JOB.status())
            match = re.fullmatch(r"/api/frame/(\d+)", path)
            if match:
                conn, _ = _conn()
                try:
                    row = conn.execute("SELECT thumbnail_path FROM frame_analyses WHERE id = ?",
                                       (int(match.group(1)),)).fetchone()
                finally:
                    conn.close()
                if row and row["thumbnail_path"] and os.path.isfile(row["thumbnail_path"]):
                    return self._send(200, Path(row["thumbnail_path"]).read_bytes(), "image/jpeg",
                                      {"Cache-Control": "max-age=3600"})
                return self._send(404, {"error": "no frame"})
            if path == "/api/assets":
                return self._send(200, self.assets())
            return self._send(404, {"error": "not found"})
        except Exception as error:
            return self._send(500, {"error": str(error)})

    def state(self):
        settings = _settings()
        try:
            models, ollama = analyze.ollama_models(settings), None
        except Exception as error:
            models, ollama = [], f"Ollama not reachable at {settings['ollama_url']}"
        conn, _ = _conn()
        try:
            stats = db.library_stats(conn, settings.get("sources") or [])
        finally:
            conn.close()
        speech_python = config.find_transcribe_python(settings)
        from .version import VERSION
        return {
            "version": VERSION,
            "settings": settings, "models": models, "ollama_error": ollama, "stats": stats,
            "job": JOB.status(), "presets": config.PRESETS,
            "speech": {"available": bool(speech_python) and settings.get("transcribe") != "off"
                       and (not config.FROZEN or config.whisper_model_dir(settings.get("whisper_model")) is not None),
                       "python": speech_python},
            "suggested_root": settings.get("organize_root") or suggest_organize_root(settings.get("sources") or []),
        }

    def assets(self):
        conn, _ = _conn()
        try:
            rows = conn.execute(
                """SELECT id, filename, new_filename, folder_category, pipeline_stage, pipeline_error,
                          duration_seconds, organized_path, original_path, duplicate_of, speech_ratio,
                          ai_description FROM assets ORDER BY id DESC LIMIT 500""").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ------------------------------------------------------------ POST
    def do_POST(self):
        path = urlparse(self.path).path
        if not self._host_ok() or not self._authorized():
            return self._send(403, {"error": "forbidden"})
        try:
            body = self._json_body()
            if path == "/api/settings":
                before = list(_settings().get("sources") or [])
                updated = _update_settings(body)
                if "sources" in body and list(updated.get("sources") or []) != before and not JOB.busy():
                    JOB.reset("idle")   # a different folder: don't keep showing the last folder's run
                return self._send(200, {"settings": updated})
            if path == "/api/update/check":
                return self._send(200, update.check(force=True))
            if path == "/api/update/install":
                if JOB.busy():
                    return self._send(409, {"error": "FolderX is busy. Wait for it to finish or press Stop first."})
                started = update.install(lambda: QUITTER())
                return self._send(200, {"started": bool(started)})
            if path == "/api/setup/install":
                started = setup.install(str(body.get("component") or ""))
                return self._send(200, {"started": bool(started)})
            if path == "/api/setup/cancel":
                setup.cancel(str(body.get("component") or ""))
                return self._send(200, {"ok": True})
            if path == "/api/pick-folder":
                return self._send(200, {"path": pick_folder()})
            if path == "/api/analyze":
                settings = _settings()
                folders = [f for f in (body.get("folders") or settings.get("sources") or []) if f]
                missing = [f for f in folders if not os.path.isdir(f)]
                if not folders:
                    return self._send(400, {"error": "Add at least one footage folder first."})
                if missing:
                    return self._send(400, {"error": "Folder not found: " + ", ".join(missing)})
                settings = _update_settings({"sources": folders})
                JOB.start("analyze", pipeline.run_analysis, settings, folders)
                return self._send(200, {"ok": True})
            if path == "/api/stop":
                JOB.stop()
                return self._send(200, {"ok": True})
            if path == "/api/search":
                settings = _settings()
                analyze.configure(settings)
                conn, _ = _conn()
                try:
                    result = search.search(conn, settings["db_path"], body.get("query", ""),
                                           limit=int(body.get("limit", 12)), kind=body.get("kind", "all"),
                                           roll=body.get("roll") or None)
                finally:
                    conn.close()
                return self._send(200, result)
            if path in ("/api/organize/preview", "/api/organize/execute"):
                root = (body.get("root") or "").strip()
                mode = body.get("mode") or "link"
                if not root or not os.path.isabs(root):
                    return self._send(400, {"error": "Choose a full folder path for the organized footage."})
                _update_settings({"organize_root": root, "organize_mode": mode})
                if path.endswith("preview"):
                    conn, _ = _conn()
                    try:
                        plan = organize.build_plan(conn, root, mode, _settings().get("sources") or None)
                    finally:
                        conn.close()
                    plan["items"] = plan["items"][:1000]
                    return self._send(200, plan)
                if body.get("confirm") is not True:
                    return self._send(400, {"error": "Organizing needs confirmation."})
                JOB.start("organize", pipeline.run_organize, _settings(), root, mode)
                return self._send(200, {"ok": True})
            if path == "/api/organize/undo":
                if JOB.busy():
                    return self._send(409, {"error": "FolderX is busy. Wait or stop it first."})
                conn, settings = _conn()
                try:
                    result = organize.undo(conn, settings["db_path"], body.get("root") or settings.get("organize_root"))
                finally:
                    conn.close()
                return self._send(200, result)
            if path == "/api/open":
                target = body.get("path") or ""
                conn, _ = _conn()
                try:
                    known = conn.execute(
                        "SELECT 1 FROM assets WHERE original_path = ? OR organized_path = ?", (target, target)).fetchone()
                finally:
                    conn.close()
                if not known or not os.path.exists(target):
                    return self._send(404, {"error": "file not found"})
                open_in_explorer(target)
                return self._send(200, {"ok": True})
            return self._send(404, {"error": "not found"})
        except RuntimeError as error:
            return self._send(409, {"error": str(error)})
        except ValueError as error:
            return self._send(400, {"error": str(error)})
        except Exception as error:
            return self._send(500, {"error": str(error)})


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys as _sys
        error = _sys.exc_info()[1]
        if isinstance(error, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return      # browser went away mid-request: harmless
        super().handle_error(request, client_address)


def make_server(host="127.0.0.1", port=8770):
    return QuietServer((host, port), Handler)


def serve(host="127.0.0.1", port=8770, open_browser=True):
    db.ensure_schema(_settings()["db_path"])
    url = f"http://{host}:{port}/"
    try:
        server = QuietServer((host, port), Handler)
    except OSError:
        print(f"\nFolderX is already running (port {port} is in use).")
        print("Close the other black FolderX window first. If you can't find it, run this in PowerShell:")
        print('  Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*folderx_app.py*" '
              '-or $_.CommandLine -like "*whisper_helper.py*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }')
        return
    print(f"FolderX is running at {url}  (close this window or press Ctrl+C to quit)")
    print(f"Database: {_settings()['db_path']}")
    if open_browser:
        import webbrowser
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        JOB.stop()
        server.server_close()
