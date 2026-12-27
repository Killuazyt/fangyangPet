"""A passive corner banner for idle notices hidden by fullscreen mode."""

from __future__ import annotations

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFrame, QGraphicsDropShadowEffect, QPushButton, QWidget

from .theme import colors
from .widgets import column, label, row


class IdleBanner(QWidget):
    opened = Signal()

    def __init__(self, app_icon):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        panel = QFrame()
        panel.setObjectName("idleBanner")
        outer = column(self)
        outer.setContentsMargins(10, 8, 10, 12)
        outer.addWidget(panel)
        shadow = QGraphicsDropShadowEffect(panel)
        shadow.setBlurRadius(16)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 26, 23, 48))
        panel.setGraphicsEffect(shadow)

        content = column(panel, 4)
        content.setContentsMargins(17, 11, 14, 16)
        head = row(gap=8)
        logo = label("")
        logo.setPixmap(app_icon.pixmap(26, 26))
        head.addWidget(logo)
        self.brand = label("放羊", 13, 600)
        head.addWidget(self.brand)
        self.kind = label("显卡空闲", 12)
        head.addWidget(self.kind)
        head.addStretch()
        close = QPushButton("×")
        close.setAccessibleName("关闭横幅")
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.setFixedSize(26, 26)
        close.clicked.connect(self.dismiss)
        head.addWidget(close)
        content.addLayout(head)

        self.title = label("", 16, 600)
        self.note = label("", 13)
        content.addSpacing(2)
        content.addWidget(self.title)
        content.addWidget(self.note)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dismiss)

    def restyle(self, theme):
        c = colors(theme)
        self.setStyleSheet(
            "QFrame#idleBanner {background:%(card)s; border:1px solid %(line)s; border-radius:14px;}"
            "QPushButton {background:transparent; border:0; border-radius:6px; font-size:18px;"
            " padding:0; color:%(dim)s;} QPushButton:hover {background:%(hover)s;}" % c
        )
        self.kind.setStyleSheet(
            f"font-size:12px; color:{c['strong']}; background:{c['pale']};"
            "border-radius:6px; padding:2px 7px;"
        )
        self.note.setStyleSheet(f"font-size:13px;color:{c['dim']};")

    def display(self, title, note, theme, ms=8000):
        self.restyle(theme)
        bounds = QApplication.primaryScreen().availableGeometry()
        width = min(388, bounds.width() - 12)
        self.setFixedWidth(width)
        self.ensurePolished()

        def clipped(widget, text):
            return widget.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, width - 56)

        self.title.setText(clipped(self.title, title))
        lines = note.splitlines()
        shown = lines[:3] if len(lines) <= 3 else [*lines[:2], "更多内容见提醒记录"]
        self.note.setText("\n".join(clipped(self.note, line) for line in shown))
        self.setAccessibleName(title + " " + note)
        self.layout().activate()
        self.setFixedHeight(self.sizeHint().height())
        self.move(bounds.right() - self.width() - 5, bounds.bottom() - self.height() - 3)
        self.show()
        self.timer.start(ms)

    def dismiss(self):
        self.timer.stop()
        self.hide()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.dismiss()
            self.opened.emit()
        elif event.button() == Qt.MouseButton.RightButton:
            self.dismiss()
