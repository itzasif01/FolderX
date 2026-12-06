"""FolderX app package."""
import subprocess
import sys

if sys.platform == "win32":
    # The app runs without a console. Any console program it starts (FFmpeg, ffprobe, the speech helper)
    # would otherwise flash a black window. Give every child process "no window" unless set explicitly.
    _popen_init = subprocess.Popen.__init__

    def _quiet_popen_init(self, *args, **kwargs):
        if not kwargs.get("creationflags") and len(args) < 14:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        _popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _quiet_popen_init
