"""Interactive Rowlet widget shared by the desktop, banner and model viewer."""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QCursor, QImage, QLinearGradient, QColor
from PySide6.QtWidgets import QWidget

from .motion import Animator, Pose, pose_at
from .rowlet_model import DESKTOP_SIZE, draw


def draw_bird(
    p: QPainter,
    bounds: QRectF,
    t: float,
    gaze=(0.0, 0.0),
    joy=0.0,
    sleep=0.0,
    worry=0.0,
    flying=0.0,
    direction=0.0,
    shadow=True,
    **controls,
):
    """Draw one frame using the same pose controls as the running widget."""
    controls.setdefault("focus", float(gaze != (0.0, 0.0)))
    draw(p, bounds, pose_at(t, gaze, joy, sleep, worry, flying, direction, **controls), shadow=shadow)


def icon_image(size=256):
    """The tray, app and Windows executable use one identical portrait."""
    frame = QImage(768, 768, QImage.Format.Format_ARGB32_Premultiplied)
    frame.fill(0)
    rect = QRectF(0, 0, 1100, 956)
    rect.moveCenter(QPointF(384.0, 339.0))
    with QPainter(frame) as p:
        draw(p, rect, Pose(), shadow=False)
    return frame.scaled(
        size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


def draw_lit(p: QPainter, bounds: QRectF, pose: Pose, moonlight=0.0):
    """Render on a transparent surface, before compositing over a painted scene."""
    draw(p, bounds, pose)
    if moonlight > 0.0:
        p.save()
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        p.setOpacity(moonlight)
        wash = QLinearGradient(bounds.width() * 0.32, 0, bounds.width() * 0.58, bounds.height())
        wash.setColorAt(0.0, QColor(185, 241, 255, 62))
        wash.setColorAt(0.39, QColor(117, 158, 233, 28))
        wash.setColorAt(0.73, QColor(51, 61, 156, 46))
        wash.setColorAt(1.0, QColor(104, 180, 234, 51))
        p.fillRect(bounds, wash)
        p.restore()


class Bird(QWidget):
    activated = Signal()
    tapped = Signal()
    dragStarted = Signal()
    dropped = Signal()
    gesture = Signal(str)
    menuRequested = Signal(object)
    actionChanged = Signal(object)

    def __init__(self, parent=None, desktop=False):
        super().__init__(parent)
        self.desktop = desktop
        self.moonlight = 0.0
        if desktop:
            self.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.WindowDoesNotAcceptFocus
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setWindowTitle("放羊 · 木木枭")
            self.setFixedSize(*DESKTOP_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("木木枭，单击打招呼，长按摸头" + ("，双击打开监控中心" if desktop else ""))
        self.setMouseTracking(True)
        self._state = "watch"
        self._press = None
        self._moving = False
        self._stroked = False
        self._paused_at = None
        self._direction = 0.0
        self._flight_direction = None
        self._last_tap = -10.0
        self._greeting = 0
        self._buffer = QImage()
        self._start = time.monotonic()
        self.animator = Animator()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.timer.setInterval(40)

    def seconds(self):
        return time.monotonic() - self._start

    def showEvent(self, event):
        self._start = time.monotonic()
        self._last_tap = -10.0
        self._paused_at = None
        self.animator = Animator()
        self._direction = 0.0
        self.timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        self._press = None
        self._moving = False
        super().hideEvent(event)

    def freeze(self, paused):
        if paused and self._paused_at is None:
            self._paused_at = time.monotonic()
            self.timer.stop()
        elif not paused and self._paused_at is not None:
            self._start += time.monotonic() - self._paused_at
            self._paused_at = None
            if self.isVisible():
                self.timer.start()

    def play(self, action):
        self.animator.play(action, self.seconds())
        self.actionChanged.emit(self.animator.action)
        self.timer.setInterval(20)
        self.update()

    def react(self):
        self.play("wave")

    def greet(self):
        # Return to the familiar wave after a break. A second or third
        # separate tap during play gets a different response.
        now = self.seconds()
        distance = now - self._last_tap
        if distance < 0.44:
            return
        self._last_tap = now
        self._greeting = (self._greeting + 1) % 3 if distance < 5.0 else 0
        action = ("wave", "hop", "snuggle")[self._greeting]
        self.play(action)
        self.gesture.emit(action)

    def fly(self, direction):
        self._flight_direction = direction
        if self.isVisible() and self._paused_at is None:
            self.timer.setInterval(20)

    @property
    def interacting(self):
        return self._press is not None

    def set_state(self, state):
        if self._state != state:
            self._state = state
            self.animator.activity = self.seconds()

    def advance(self):
        t = self.seconds()
        m = self.mapFromGlobal(QCursor.pos())
        height = max(1, self.height())
        pointer = ((m.x() - 0.5 * self.width()) / height, m.y() / height - 0.448)
        action = self.animator.action
        if not self._stroked and self._press is not None and not self._moving and t - self._down > 0.24:
            self._stroked = True
            self.gesture.emit("pat")
        if self._moving and t - self._last_move > 0.09:
            self._direction = 0.0
        self.animator.step(
            t,
            state=self._state,
            pointer=pointer if self._flight_direction is None else None,
            dragging=self._moving or self._flight_direction is not None,
            direction=self._direction if self._flight_direction is None else self._flight_direction,
            petting=self._press is not None and not self._moving and t - self._down > 0.24,
        )
        if action != self.animator.action:
            self.actionChanged.emit(self.animator.action)
        if self.timer.interval() != self.animator.interval:
            self.timer.setInterval(self.animator.interval)
        self.update()

    def paintEvent(self, event):
        # Subpixel curves and highlights remain stable at fractional Windows
        # display scales. Reuse the allocation for all frames of the same size.
        dpr = self.devicePixelRatioF()
        pixels = self.size() * dpr
        # Downsample in whole physical pixels. A fractional target rectangle
        # would sample the contours differently depending on window position.
        size = pixels * 2 if pixels.height() < 595 else pixels
        if self._buffer.size() != size:
            self._buffer = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
        self._buffer.fill(0)
        with QPainter(self._buffer) as p:
            draw_lit(p, QRectF(self._buffer.rect()), self.animator.pose, self.moonlight)
        frame = self._buffer
        if size != pixels:
            frame = frame.scaled(
                pixels, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        frame.setDevicePixelRatio(dpr)
        with QPainter(self) as p:
            p.drawImage(QPointF(), frame)
        # The backing store is also a paint device for the next frame.
        if frame is self._buffer:
            frame.setDevicePixelRatio(1.0)

    def mousePressEvent(self, event):
        if self._paused_at is not None:
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.menuRequested.emit(event.globalPosition().toPoint())
        elif event.button() == Qt.MouseButton.LeftButton:
            self._stroked = False
            self._press = self._last = event.globalPosition().toPoint()
            self._down = self._last_move = self.seconds()
            self.animator.activity = self._down
            self._offset = self._press - self.pos()
            self._direction = 0.0
            self.timer.setInterval(20)

    def mouseMoveEvent(self, event):
        if not self.desktop or self._press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        pos = event.globalPosition().toPoint()
        if not self._moving and (pos - self._press).manhattanLength() > 6:
            self._moving = True
            self.dragStarted.emit()
            self.gesture.emit("lift")
        if self._moving:
            now = self.seconds()
            velocity = (pos.x() - self._last.x()) / max(now - self._last_move, 0.007)
            self._direction = math.tanh(velocity / 670.0)
            self._last = pos
            self._last_move = now
            self.move(pos - self._offset)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        if self._moving:
            self.keep_visible()
            self.dropped.emit()
            self.gesture.emit("drop")
        elif self.seconds() - self._down <= 0.24:
            self.greet()
            self.tapped.emit()
        self._moving = False
        self._press = None

    def keep_visible(self):
        rect = self.screen().availableGeometry()
        self.move(
            max(rect.left(), min(self.x(), rect.right() - self.width() + 1)),
            max(rect.top(), min(self.y(), rect.bottom() - self.height() + 1)),
        )

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            self.activated.emit()
