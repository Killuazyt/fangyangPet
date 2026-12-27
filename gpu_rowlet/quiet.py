"""Turn short native activity samples into a stable, observable desktop state."""

from __future__ import annotations

from queue import Empty, SimpleQueue
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from .activity import QuietPeriod


def _observe(probe, stop, wake, results):
    # No QObject or GUI references in the worker. A slow device or driver
    # cannot stall the pet, and an old reading cannot outlive a setting change.
    while not stop.is_set():
        wake.clear()
        started = monotonic()
        try:
            value = probe.background()
        except (OSError, AttributeError, RuntimeError):
            value = ""
        results.put((started, value))
        wake.wait(1.0)


class QuietMonitor(QObject):
    changed = Signal(str)
    ready = Signal()

    def __init__(self, parent, probe, clock=monotonic):
        super().__init__(parent)
        self.probe = probe
        self._clock = clock
        self._period = QuietPeriod()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.enabled = False
        self.checking = False
        self.reason = ""
        self._background = ""
        self._stop = None
        self._wake = None
        self.last_sample = 0.0
        self._results = None

    @property
    def manual(self):
        return self._period.manual

    def toggle_manual(self):
        self._period.manual = not self.manual
        self.refresh()

    def enable(self, enabled):
        if enabled == self.enabled:
            return
        self.stop()
        self.enabled = enabled
        if enabled and self.probe is not None:
            self._stop, self._wake, self._results = Event(), Event(), SimpleQueue()
            self.checking = True
            self._deadline = self._clock() + 1.8
            Thread(
                target=_observe,
                args=(self.probe, self._stop, self._wake, self._results),
                name="rowlet-quiet",
                daemon=True,
            ).start()
            # No flash at login. Wait briefly for the first meeting check.
            self.timer.start(60)
        self.refresh()

    def request_sample(self):
        if self._wake is None:
            return None
        stamp = monotonic()
        self._wake.set()
        return stamp

    def refresh(self):
        now = self._clock()
        initial = self.checking
        screen = ""
        if self.enabled and self.probe is not None:
            try:
                while True:
                    self.last_sample, self._background = self._results.get_nowait()
                    self.checking = False
            except Empty:
                pass
            if self.checking and now >= self._deadline:
                self.checking = False
            try:
                screen = self.probe.screen()
            except (OSError, AttributeError, RuntimeError):
                pass
        # A full-screen foreground app must never mask a meeting running
        # in the background. Only a plain full-screen state allows idle toasts.
        detected = screen or self._background
        if screen == "全屏应用" and self._background:
            detected = self._background
        reason = self._period.update(now, detected, self.enabled)
        if reason != self.reason:
            self.reason = reason
            self.changed.emit(reason)
        if initial and not self.checking and self.enabled:
            self.timer.setInterval(480)
            self.ready.emit()
        return bool(self.reason) or self.checking

    def stop(self):
        self.timer.stop()
        if self._stop is not None:
            self._stop.set()
            self._wake.set()
        self._stop = self._wake = self._results = None
        self.last_sample = 0.0
        self._background = ""
        self.checking = False
        self.enabled = False
