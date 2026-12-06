"""Speech transcription through a long-running helper process.

The helper is watched: if it stops answering, or the graphics card's libraries
fail, it is restarted on the CPU and the file is tried again. FolderX never
waits forever on speech.
"""
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

from . import config

HELPER = Path(__file__).with_name("whisper_helper.py")
START_STEP_TIMEOUT = 240  # each startup step (a first start may also download the model)
DEVICE_FILE = config.CACHE_DIR / "speech_device.json"
SILENCE_TIMEOUT = 300     # no message from the helper for this long = stuck
GPU_WORDS = ("cublas", "cudnn", "cuda", "cufft", "nvrtc", "out of memory", ".dll")


class Transcriber:
    def __init__(self, settings, log=print):
        self.log = log
        self.python = config.find_transcribe_python(settings)
        self.model = settings.get("whisper_model", "large-v3-turbo")
        self.device = settings.get("whisper_device") or self._remembered_device(self.python) or "auto"
        self.cancelled = lambda: False
        self.proc = None
        self.messages = None
        self.available = bool(self.python) and settings.get("transcribe", "auto") != "off"
        self.reason = "" if self.python else "no Python with faster-whisper found"
        if settings.get("transcribe") == "off":
            self.reason = "turned off in settings"
        elif config.FROZEN and self.available and not config.whisper_model_dir(self.model):
            # packaged app: the speech model comes from Models & setup (with a progress bar)
            self.available = False
            self.reason = "speech model not installed (Models & setup)"

    # ---------------------------------------------------------------- process
    @staticmethod
    def _remembered_device(python):
        try:
            data = json.loads(DEVICE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        # only valid for the speech environment it was measured with
        return data.get("device") if data.get("python") == python else None

    def _remember_cpu(self, reason):
        try:
            DEVICE_FILE.parent.mkdir(parents=True, exist_ok=True)
            DEVICE_FILE.write_text(json.dumps({"device": "cpu", "python": self.python, "reason": reason[:300]}),
                                   encoding="utf-8")
        except OSError:
            pass

    def _wait_ready(self):
        """Wait for the helper's 'ready', allowing START_STEP_TIMEOUT per startup step."""
        while True:
            waited = 0
            message = None
            while waited < START_STEP_TIMEOUT:
                if self.cancelled():
                    return {"cancelled": True}
                message = self._next(5)
                if message and message.get("timeout"):
                    waited += 5
                    continue
                break
            else:
                return {"fatal": f"a startup step took longer than {START_STEP_TIMEOUT // 60} minutes"}
            if message is None:
                return {"fatal": "speech helper closed during startup"}
            if "status" in message:
                continue
            return message

    def start(self):
        if not self.available:
            return False
        if self.proc and self.proc.poll() is None:
            return True
        env = dict(os.environ, PYTHONIOENCODING="utf-8", HF_HUB_DISABLE_TELEMETRY="1",
                   FOLDERX_FFMPEG=config.ffmpeg_bin(), FOLDERX_CUDA_DIR=str(config.CUDA_DIR))
        local_model = config.whisper_model_dir(self.model)
        model = str(local_model) if local_model else self.model
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if config.FROZEN:     # packaged app: the helper is folderx-helper.exe
            command = [self.python, "--whisper-helper", model, self.device]
        else:
            command = [self.python, "-u", str(HELPER), model, self.device]
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", env=env, creationflags=flags,
        )
        self.messages = queue.Queue()
        threading.Thread(target=self._reader, args=(self.proc, self.messages), daemon=True).start()
        first = self._wait_ready()
        if first.get("cancelled"):
            self.stop()
            return False
        if not first.get("ready"):
            reason = first.get("fatal") or "speech helper did not start"
            self.stop()
            if self.device != "cpu":
                self.log(f"Speech on the graphics card failed ({reason[:140]}); using the CPU from now on")
                self.device = "cpu"
                self._remember_cpu(reason)
                return self.start()
            self.available = False
            self.reason = reason
            return False
        if first.get("gpu_problem") and first.get("device") == "cpu":
            self._remember_cpu(first["gpu_problem"])
            self.log("Speech can't use the graphics card on this PC (missing NVIDIA CUDA 12 libraries); "
                     "using the CPU instead, which is slower. FolderX will remember this.")
        self.log(f"Speech model {self.model} ready on {'graphics card' if first.get('device') == 'cuda' else 'CPU'}")
        self.device = first.get("device") or self.device
        return True

    @staticmethod
    def _reader(proc, messages):
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                messages.put(json.loads(line))
            except json.JSONDecodeError:
                messages.put({"note": line[:300]})
        messages.put(None)       # helper ended

    def _next(self, timeout):
        try:
            return self.messages.get(timeout=timeout)
        except queue.Empty:
            return {"timeout": True}

    def stop(self):
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc = None

    # ---------------------------------------------------------------- work
    def _run_once(self, path, duration, progress, cancelled):
        self.proc.stdin.write(json.dumps({"path": str(path), "duration": duration}) + "\n")
        self.proc.stdin.flush()
        while True:
            if cancelled():
                self.stop()
                return None, None
            message = self._next(5)
            if message and message.get("timeout"):
                waited = getattr(self, "_waited", 0) + 5
                self._waited = waited
                if waited >= SILENCE_TIMEOUT:
                    self._waited = 0
                    return None, "speech helper stopped responding"
                continue
            self._waited = 0
            if message is None:
                if cancelled():
                    return None, None
                return None, "speech helper stopped unexpectedly"
            if "progress" in message and progress:
                progress(message["progress"])
            elif message.get("done"):
                return message, None
            elif "error" in message:
                return None, message["error"]

    def transcribe(self, path, duration, progress=None, cancelled=lambda: False):
        """Returns the result, or None if speech could not be read for this file."""
        self.cancelled = cancelled
        for attempt in range(2):
            if cancelled():
                return None
            if not self.start():
                return None
            try:
                result, problem = self._run_once(path, duration, progress, cancelled)
            except (OSError, ValueError) as error:
                result, problem = None, f"speech helper failed: {error}"
            if result is not None or problem is None:
                return result
            hang = "respond" in problem or "unexpectedly" in problem
            gpu_issue = any(word in problem.lower() for word in GPU_WORDS) or hang
            if not gpu_issue:
                raise RuntimeError(problem)      # a problem with this file only: keep the model loaded
            self.stop()
            if attempt == 0 and gpu_issue and self.device != "cpu":
                self.log(f"Speech problem on the graphics card ({problem[:120]}); restarting on the CPU")
                self.device = "cpu"
                self._remember_cpu(problem)
                continue
            if attempt == 0 and ("respond" in problem or "unexpectedly" in problem):
                self.log(f"Speech helper problem ({problem}); restarting it")
                continue
            raise RuntimeError(problem)
        return None


def save_transcript(conn, asset_id, result, duration):
    conn.execute("DELETE FROM transcripts WHERE asset_id = ?", (asset_id,))
    conn.execute("DELETE FROM transcript_search_index WHERE asset_id = ?", (asset_id,))
    speech = 0.0
    for segment in result.get("segments", []):
        conn.execute(
            "INSERT INTO transcripts (asset_id, start_seconds, end_seconds, text, speaker) VALUES (?,?,?,?,NULL)",
            (asset_id, segment["start"], segment["end"], segment["text"]),
        )
        speech += max(0.0, segment["end"] - segment["start"])
    ratio = round(min(1.0, speech / duration), 3) if duration else 0.0
    conn.execute("UPDATE assets SET speech_ratio = ? WHERE id = ?", (ratio, asset_id))
    conn.commit()
    return ratio
