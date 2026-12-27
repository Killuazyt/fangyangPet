"""Compact speech balloon anchored to the pet, including at monitor edges."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from .theme import colors
from .widgets import column, icon, label, row


class Bubble(QWidget):
    dismissed = Signal()
    tail = 7
    inset = 8
    padding_x = 12
    padding_y = 7
    line_gap = 2

    def __init__(self, pet):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.pet = pet
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.c = colors("light")
        self.warning = False
        self.below = False
        self.tip = 0
        self.content = column(self, self.line_gap)
        heading = row(gap=5)
        heading.addStretch()
        self.symbol = label("")
        self.symbol.setFixedSize(14, 14)
        self.symbol.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.addWidget(self.symbol)
        self.title = label("", 13, 600)
        heading.addWidget(self.title)
        heading.addStretch()
        self.heading_prefix = self.symbol.width() + heading.spacing()
        self.content.addLayout(heading)
        self.note = label("", 12)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.content.addWidget(self.note)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)

    def restyle(self, theme):
        self.c = c = colors(theme)
        accent = c["bad" if self.warning else "strong"]
        self.symbol.setPixmap(icon("bell", accent).pixmap(14, 14))
        self.title.setStyleSheet(f"color:{accent};font-size:13px;font-weight:600;")
        self.note.setStyleSheet(f"color:{c['ink']};font-size:12px;")
        self.update()

    def display(self, title, note, theme, ms=7200, *, warning=False):
        self.warning = warning
        self.restyle(theme)
        self.ensurePolished()
        self.setAccessibleName(title + " " + note)
        # A long host name may have no spaces. Preserve both the start and
        # the actual GPU number, with the full message still in the log.
        bounds = self.pet.screen().availableGeometry()
        fixed = 2 * (self.inset + self.padding_x)
        available = max(1, min(300, bounds.width() - fixed - 8))
        lines = note.splitlines()
        if len(lines) > 5:
            lines = lines[:4] + ["更多内容见提醒记录"]
        tm, nm = self.title.fontMetrics(), self.note.fontMetrics()
        title_width = tm.horizontalAdvance(title) + self.heading_prefix
        widest = max([title_width, *(nm.horizontalAdvance(s) for s in lines)])
        width = min(available, max(106, widest + 4))

        def short(s):
            if " · GPU " in s:
                name, tail = s.rsplit(" · GPU ", 1)
                suffix = " · GPU " + tail
                left = width - nm.horizontalAdvance(suffix) - 3
                if left > 32:
                    return nm.elidedText(name, Qt.TextElideMode.ElideRight, left) + suffix
            return nm.elidedText(s, Qt.TextElideMode.ElideMiddle, width - 2)

        self.title.setText(tm.elidedText(title, Qt.TextElideMode.ElideRight, width - self.heading_prefix - 2))
        self.note.setText("\n".join(short(line) for line in lines))
        self.note.setFixedWidth(width)
        heading_height = max(self.symbol.height(), self.title.sizeHint().height())
        height = heading_height + self.line_gap + self.note.sizeHint().height()
        self.setFixedSize(width + fixed, height + 2 * (self.inset + self.padding_y) + self.tail)
        self.anchor()
        self.show()
        self.timer.start(ms)

    def anchor(self):
        rect = self.pet.screen().availableGeometry()
        pet = self.pet.geometry()
        center = pet.center().x()
        x = max(rect.left(), min(center - self.width() // 2, rect.right() - self.width() + 1))
        y = pet.y() + int(pet.height() * 0.045) - self.height() + self.inset
        self.below = y < rect.top() and rect.bottom() - pet.bottom() > pet.y() - rect.top()
        if self.below:
            y = pet.bottom() - int(pet.height() * 0.02) - self.inset
        self.tip = max(32, min(self.width() - 32, center - x))
        self.content.setContentsMargins(
            self.inset + self.padding_x,
            self.inset + self.padding_y + self.tail * self.below,
            self.inset + self.padding_x,
            self.inset + self.padding_y + self.tail * (not self.below),
        )
        self.move(x, max(rect.top(), min(y, rect.bottom() - self.height() + 1)))
        self.update()

    def paintEvent(self, event):
        body = QRectF(self.rect()).adjusted(self.inset, self.inset, -self.inset, -self.inset - self.tail)
        tip = QPainterPath()
        x, y = self.tip, body.bottom()
        tip.moveTo(x - 10, y - 1)
        tip.cubicTo(x - 5, y, x - 2, y + self.tail, x, y + self.tail)
        tip.cubicTo(x + 2, y + self.tail, x + 5, y, x + 10, y - 1)
        tip.closeSubpath()
        path = QPainterPath()
        path.addRoundedRect(body, 13, 13)
        path = path.united(tip)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.below:
                p.translate(0, self.height())
                p.scale(1, -1)
            shadow = path.translated(0, -2 if self.below else 2)
            for size in range(12, 0, -2):
                p.strokePath(
                    shadow,
                    QPen(
                        QColor(0, 31, 26, 1 + (16 - size) // 3),
                        size,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    ),
                )
            p.fillPath(path, QColor(self.c["card"]))
            p.strokePath(path, QPen(QColor(self.c["line"]), 1.0))

    def mousePressEvent(self, event):
        self.timer.stop()
        self.hide()
        if event.button() == Qt.MouseButton.LeftButton:
            self.pet.activated.emit()
        else:
            self.dismissed.emit()
