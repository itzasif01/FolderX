"""FolderX in its own window (no browser).

The same local server and page as before, shown in a native window through pywebview
(Microsoft Edge WebView2 on Windows, which Windows 10/11 already include).
"""
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

from . import config, db, server, setup, update

DEFAULT_PORT = 8770


def available():
    try:
        import webview  # noqa: F401
        return True
    except Exception:
        return False


def _port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _other_folderx_running(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as response:
            headers = response.headers
    except urllib.error.HTTPError as error:
        headers = error.headers
    except Exception:
        return False
    return (headers.get("Server") or "").startswith("FolderX")


def _message(text, title="FolderX"):
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    else:
        print(text)


WEBVIEW2_KEY = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def webview2_installed():
    """Windows' built-in web view (Edge WebView2) that draws the window. On by default in Windows 11
    and current Windows 10; without it the app opens in the browser instead."""
    if sys.platform != "win32":
        return True
    import winreg
    for root, path in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + WEBVIEW2_KEY),
                       (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + WEBVIEW2_KEY),
                       (winreg.HKEY_CURRENT_USER, "Software\\" + WEBVIEW2_KEY)):
        try:
            with winreg.OpenKey(root, path) as key:
                version, _ = winreg.QueryValueEx(key, "pv")
                if version and version != "0.0.0.0":
                    return True
        except OSError:
            continue
    return False


def _log_to_file():
    """A windowed app has no console: keep messages in logs/folderx.log for troubleshooting."""
    if not config.FROZEN and sys.stdout is not None and sys.stderr is not None:
        return
    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        log = open(config.LOG_DIR / "folderx.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    log.write(f"\n--- FolderX started {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
    sys.stdout = log
    sys.stderr = log


def _say(text):
    print(time.strftime("%H:%M:%S ") + text, flush=True)


def _browser_fallback(port, reason):
    """The window could not open: use the browser, and keep a way to quit."""
    import webbrowser
    _say("window failed, using the browser: " + reason)
    webbrowser.open(f"http://127.0.0.1:{port}/")
    _message("FolderX could not open its own window, so it opened in your browser instead.\n\n"
             f"Reason: {reason[:300]}\n\nDetails: {config.LOG_DIR / 'folderx.log'}\n\n"
             "Keep this message open while you use FolderX. Click OK to quit FolderX.")


def run(settings):
    _log_to_file()
    _say(f"FolderX desktop start (data: {config.WORKSPACE})")
    port = DEFAULT_PORT
    if not _port_free(port):
        if _other_folderx_running(port):
            _say("another FolderX is already running on port 8770")
            _message("FolderX is already open.\n\nIf you can't see it, close the black FolderX window "
                     "(the developer copy) or restart the PC.")
            return
        with socket.socket() as s:                     # something else uses 8770: take any free port
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    server.SETTINGS.update(settings)
    db.ensure_schema(server._settings()["db_path"])
    httpd = server.make_server("127.0.0.1", port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _say(f"server on port {port}")
    setup.refresh_sizes()
    update.start_check_in_background()
    threading.Thread(target=lambda: setup.ollama_installed() and setup.start_ollama(), daemon=True).start()

    def quit_all():
        server.JOB.stop()
        httpd.shutdown()
        httpd.server_close()
        os._exit(0)          # also ends helper threads (speech, downloads)

    if not webview2_installed():
        _browser_fallback(port, "Microsoft Edge WebView2 is not installed "
                                "(https://developer.microsoft.com/microsoft-edge/webview2/)")
        quit_all()
    try:
        import faulthandler
        import logging
        logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                            format="%(asctime)s %(name)s %(levelname)s %(message)s")
        logging.getLogger("pywebview").setLevel(logging.DEBUG)
        if sys.stderr is not None and hasattr(sys.stderr, "fileno"):
            try:   # a hard crash (inside Windows/.NET code) still writes where it happened
                faulthandler.enable(file=sys.stderr, all_threads=True)
            except Exception:
                pass
            try:   # if the window has not appeared after 40 s, write where the program is stuck
                faulthandler.dump_traceback_later(40, repeat=False, file=sys.stderr)
            except Exception:
                pass
        import webview
        from importlib.metadata import version as _version
        try:
            _say("opening window (pywebview " + _version("pywebview") + ")")
        except Exception:
            _say("opening window")
        window = webview.create_window(
            "FolderX", f"http://127.0.0.1:{port}/", width=920, height=720, min_size=(760, 560),
            background_color="#F6F1EC", text_select=True)

        def pick():
            kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
            if kind is None:
                kind = webview.FOLDER_DIALOG
            result = window.create_file_dialog(kind)
            if not result:
                return ""
            return result[0] if isinstance(result, (list, tuple)) else result

        server.PICKER = pick

        def quit_for_update():
            try:
                window.destroy()          # webview.start() returns, then everything shuts down below
            except Exception:
                quit_all()
        server.QUITTER = quit_for_update

        def on_closing():
            if server.JOB.busy() and sys.platform == "win32":
                import ctypes
                answer = ctypes.windll.user32.MessageBoxW(
                    None, "FolderX is still working.\n\nClose anyway? Next time it continues where it stopped.",
                    "FolderX", 0x34)          # Yes/No, warning icon
                return answer == 6            # False keeps the window open
            return True
        window.events.closing += on_closing

        def on_shown():
            _say("window shown")
            try:
                faulthandler.cancel_dump_traceback_later()
            except Exception:
                pass
        window.events.shown += on_shown
        # Windows needs a real .ico here (a PNG crashes the window); other systems take the PNG
        icon = config.APP_DIR / "ui" / ("folderx.ico" if sys.platform == "win32" else "folderx.png")
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, private_mode=True,
                      storage_path=str(config.CACHE_DIR / "webview"), icon=str(icon) if icon.is_file() else None)
        _say("window closed")
    except Exception as error:
        import traceback
        traceback.print_exc()
        server.PICKER = None
        _browser_fallback(port, f"{type(error).__name__}: {error}")
    quit_all()
