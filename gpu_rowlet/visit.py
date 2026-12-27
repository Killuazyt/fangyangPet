"""A short, non-activating delivery flight on the pet's current monitor."""

from __future__ import annotations

import math
from time import monotonic

from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal

from .motion import clamp, smooth


def waypoint(start: QPoint, end: QPoint, progress: float, bounds: QRect) -> QPoint:
    """Ease into a rising arc and brake above the landing position."""
    t = clamp(progress)
    u = smooth(t)
    dx, dy = end.x() - start.x(), end.y() - start.y()
    distance = math.hypot(dx, dy)
    # Zero endpoint velocities, with a smaller turn as the feet approach home.
    wave = math.sin(math.pi * u)
    height = min(124, 0.157 * distance, 0.15 * bounds.height())
    lean = min(53, 0.065 * distance)
    x = start.x() + dx * u + lean * wave * math.sin(2 * math.pi * u) * (1 if dx >= 0 else -1)
    y = start.y() + dy * u - height * wave
    return QPoint(
        round(clamp(x, bounds.left(), bounds.right())), round(clamp(y, bounds.top(), bounds.bottom()))
    )


def flight_seconds(start, end):
    distance = math.hypot(end.x() - start.x(), end.y() - start.y())
    return 0.72 + min(0.75, distance / 1420)


class IdleVisit(QObject):
    arrived = Signal()
    lifted = Signal()
    finished = Signal()
    hold_seconds = 6.6

    def __init__(self, parent, pet, bubble, *, clock=monotonic):
        super().__init__(parent)
        self.pet = pet
        self.bubble = bubble
        self.clock = clock
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.phase = ""
        self.centered = False
        self.was_visible = False
        self.preview = False
        self.started = 0.0
        self.duration = 0.0
        self._messages = []
        self._on_return = None
        self.pet.dragStarted.connect(self.take_over)

    @property
    def active(self):
        return bool(self.phase)

    def restyle(self, theme):
        if self.active:
            title, info, _, warning = self.payload
            self.payload = (title, info, theme, warning)
        if self._on_return:
            title, info, _, warning = self._on_return
            self._on_return = (title, info, theme, warning)

    def announce(self, title, note, theme, *, centered=True, preview=False, warning=False):
        if self.active and not self.preview and preview:
            return
        self._on_return = None
        if not self.active:
            self.was_visible = self.pet.isVisible()
            self.home = self.pet.pos()
            self._messages = []
            self._updates = []
            self.preview = preview
            self.delivered = False
        elif not preview:
            if self.preview:
                self._messages = []
                self._updates = []
                self.delivered = False
            else:
                warning = warning or self.payload[3]
            self.preview = False
        # Keep separate hosts visible if their replies arrive a second apart.
        if note not in self._messages:
            self._messages.append(note)
        self._messages = self._messages[-4:]
        info = "\n".join(self._messages + self._updates)
        self.payload = (title, info, theme, warning)
        self.bubble.title.setText(title)
        self.bubble.note.setText(info)
        self.bubble.timer.stop()
        self.centered = centered
        if not self.pet.isVisible():
            self.pet.show()
        area = self.pet.screen().availableGeometry()
        width, height = self.pet.width(), self.pet.height()
        self.bounds = QRect(
            area.x(), area.y(), max(1, area.width() - width + 1), max(1, area.height() - height + 1)
        )
        center = QPoint(self.bounds.center().x(), self.bounds.center().y() + min(18, height // 12))
        center.setY(min(self.bounds.bottom(), center.y()))
        if not centered or (self.pet.pos() - center).manhattanLength() < 22:
            self._land()
        elif self.phase != "in":
            self._depart("in", center)

    def append_status(self, title, note, theme, *, warning=False):
        """Keep an incoming launch receipt with the matching idle message."""
        if not self.active:
            return
        extra = note if title in note else title + " · " + note
        if extra not in self._updates:
            self._updates.append(extra)
        self._updates = self._updates[-2:]
        info = "\n".join(self._messages + self._updates)
        self.payload = (self.payload[0], info, theme, warning or self.payload[3])
        if self.phase == "here":
            self._land()
        elif self.phase == "in":
            self.bubble.note.setText(info)
        else:
            # A late receipt shouldn't teleport the bird mid-flight. Only
            # show it at home after a normal landing in desktop pet mode.
            self._on_return = (title, note, theme, warning)

    def _depart(self, phase, destination):
        self.bubble.hide()
        self.phase = phase
        self.start_pos = self.pet.pos()
        self.end_pos = destination
        v = destination - self.start_pos
        distance = math.hypot(v.x(), v.y())
        self.direction = v.x() / max(1.0, distance)
        self.duration = flight_seconds(self.start_pos, self.end_pos)
        self.started = self.clock()
        self.pet.fly(self.direction)
        if phase == "in" and not self.delivered:
            self.lifted.emit()
        self.timer.start(16)

    def _land(self):
        self.phase = "here"
        self.pet.fly(None)
        if not self.delivered:
            self.pet.play("report")
        title, note, theme, warning = self.payload
        self.bubble.display(title, note, theme, warning=warning)
        self.bubble.timer.stop()
        self.started = self.clock()
        self.timer.start(round(1000 * self.hold_seconds))
        if not self.delivered:
            self.delivered = True
            self.arrived.emit()

    def advance(self):
        if not self.active:
            return
        age = self.clock() - self.started
        if age < 0 or age > self.hold_seconds + 3 or not self.pet.isVisible():
            self.cancel()
            return
        if self.phase == "here":
            if age < self.hold_seconds:
                self.timer.start(max(1, round((self.hold_seconds - age) * 1000)))
            elif self.centered and self.pet.pos() != self.home:
                self._depart("out", self.home)
            else:
                self.cancel()
            return
        if self.pet.screen().availableGeometry().topLeft() != self.bounds.topLeft():
            self.cancel()
            return
        # Let the wings unfold before the window starts travelling.
        t = (age - 0.14) / (self.duration - 0.14)
        self.pet.move(waypoint(self.start_pos, self.end_pos, t, self.bounds))
        if t >= 1:
            if self.phase == "in":
                self._land()
            else:
                pending = self._on_return
                self.cancel()
                if pending and self.pet.isVisible():
                    title, note, theme, warning = pending
                    self.bubble.display(title, note, theme, warning=warning)

    def take_over(self):
        if self.active:
            self.cancel(keep=True)

    def cancel(self, *, keep=False):
        if not self.active:
            return
        self.timer.stop()
        self.phase = ""
        self.pet.fly(None)
        self.bubble.timer.stop()
        self.bubble.hide()
        if not keep:
            if not self.was_visible:
                self.pet.hide()
            self.pet.move(self.home)
            self.pet.keep_visible()
        self._messages.clear()
        self._on_return = None
        self.finished.emit()
