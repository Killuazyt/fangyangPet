"""Short, local, non-musical effects. Gain is applied to our PCM data only."""

from __future__ import annotations

from array import array
from functools import lru_cache
from io import BytesIO
import sys
import wave

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication

from .config import BUNDLED_ROOT


DEFAULT_VOLUME = 35
CLIPS = ("notice", "answer", "coo", "drowsy", "flight", "settle", "ruffle")
# Timings are relative to the start of an intentional gesture. Passive
# glances, sleep loops and background monitoring have no sound cues.
CUES = {
    "wave": ("answer", 350),
    "tilt": ("answer", 610),
    "fly": ("flight", 40),
    "doze": ("drowsy", 1090),
    "dream": ("drowsy", 1490),
    "report": ("notice", 200),
    "stretch": ("ruffle", 420),
    "hop": ("settle", 670),
    "snuggle": ("coo", 460),
    "pat": ("coo", 0),
    "lift": ("flight", 0),
    "drop": ("settle", 0),
}


def check_volume(value):
    if type(value) is not int or not 0 <= value <= 100:
        raise ValueError("木木枭音量应为 0 到 100 的整数。")
    return value


@lru_cache(maxsize=24)
def pcm(key, volume):
    if key not in CLIPS:
        raise ValueError("未知的木木枭音效。")
    gain = check_volume(volume) / 100.0
    with wave.open(str(BUNDLED_ROOT / "assets" / "sound" / f"{key}.wav"), "rb") as src:
        if (src.getnchannels(), src.getsampwidth(), src.getframerate()) != (
            1,
            2,
            24000,
        ) or src.getnframes() > 72000:
            raise ValueError("提示音格式无效。")
        samples = array("h", src.readframes(src.getnframes()))
    scaled = array("h", (round(s * gain) for s in samples))
    memory = BytesIO()
    with wave.open(memory, "wb") as dest:
        dest.setnchannels(1)
        dest.setsampwidth(2)
        dest.setframerate(24000)
        dest.writeframes(scaled.tobytes())
    return memory.getvalue()


class WindowsPlayer:
    """PlaySound retains the buffer until the clip is replaced or stopped."""

    def __init__(self):
        import ctypes as ct

        self._play = ct.WinDLL("winmm", use_last_error=True).PlaySoundW
        self._play.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint]
        self._play.restype = ct.c_int
        self._buffer = None

    def play(self, data):
        import ctypes as ct

        buffer = ct.create_string_buffer(data)
        # SND_ASYNC | SND_NODEFAULT | SND_MEMORY. Missing device: no beep.
        if self._play(buffer, None, 0x7):
            self._buffer = buffer
            return True
        return False

    def stop(self):
        if self._buffer is not None and self._play(None, None, 0):
            self._buffer = None


class Effects(QObject):
    def __init__(self, parent=None, *, player=None):
        super().__init__(parent)
        self.player = player
        if player is None and sys.platform == "win32" and QApplication.platformName() == "windows":
            try:
                self.player = WindowsPlayer()
            except (OSError, AttributeError):
                pass
        self.enabled = True
        self.volume = DEFAULT_VOLUME
        self.quiet = False
        self.current = None
        self.channel = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.play)

    @property
    def audible(self):
        return bool(self.enabled and not self.quiet and self.volume > 0 and self.player)

    def configure(self, enabled, volume, quiet=False):
        self.enabled = bool(enabled)
        self.volume = check_volume(volume)
        self.quiet = bool(quiet)
        if not self.audible:
            self.stop()

    def cue(self, action, *, channel="pet"):
        if not self.audible or action not in CUES:
            return
        name, delay = CUES[action]
        self.channel = channel
        self.current = name
        self.timer.stop()
        if delay:
            self.timer.start(delay)
        else:
            self.play()

    def play(self):
        self.timer.stop()
        name, self.current = self.current, None
        if not name or not self.audible:
            return
        try:
            self.player.play(pcm(name, self.volume))
        except (ValueError, EOFError, OSError, wave.Error):
            # A missing optional sound should never lose an idle notification.
            pass

    def stop(self, *, channel=None):
        if channel is not None and self.channel != channel:
            return
        self.channel = None
        self.current = None
        self.timer.stop()
        if self.player is not None:
            self.player.stop()
