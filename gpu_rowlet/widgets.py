"""Small Qt controls for the desktop dashboard, independent of the SSH clients."""

from __future__ import annotations

from functools import lru_cache
from PySide6.QtCore import QRectF, QPointF, Qt, QSize
from PySide6.QtGui import (
    QColor,
    QPainter,
    QIcon,
    QPixmap,
    QPen,
    QPainterPath,
    QLinearGradient,
    QFont,
    QFontMetrics,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QWidget,
    QFrame,
    QLabel,
    QAbstractButton,
    QButtonGroup,
    QComboBox,
    QPushButton,
    QVBoxLayout,
    QHBoxLayout,
    QSizePolicy,
)
from .config import BUNDLED_ROOT
from .puppet import Bird

# 24 unit line icons with round caps and joins.
PATHS = {
    "grid": "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    "tasks": "M4 4h16a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1 M7 9l3 3-3 3 M13 15h4",
    "user": "M16 7a4 4 0 1 1-8 0a4 4 0 0 1 8 0 M4 21v-2a8 6 0 0 1 16 0v2",
    "bell": "M4 17h16l-2-4V9a6 6 0 1 0-12 0v4z M10 20q2 2 4 0 M12 2V1",
    "add": "M5 12h14M12 5v14",
    "check": "M4 12l5 5L20 6",
    "edit": "M4 16L16 4q2-2 4 0t0 4L8 20l-5 1z M14 6l4 4",
    "trash": "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
    "settings": "M3 7h4m4 0h10M3 17h10m4 0h4 M11 7a2.5 2.5 0 1 1-5 0a2.5 2.5 0 0 1 5 0 M18 17a2.5 2.5 0 1 1-5 0a2.5 2.5 0 0 1 5 0",
    "refresh": "M20 10a8.2 8.2 0 0 0-14-4l-2 3m0-6v6h6 M4 14a8.2 8.2 0 0 0 14 4l2-3m0 6v-6h-6",
    "sun": "M17 12a5 5 0 1 1-10 0a5 5 0 0 1 10 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1",
    "moon": "M20.8 14A9 9 0 0 1 10 3.2A9 9 0 1 0 20.8 14z",
    "next": "M9 6l6 6-6 6",
    "down": "M6 9l6 6 6-6",
    "pc": "M3 4h18v13H3zM8 21h8m-4-4v4",
    "copy": "M9 8h11v13H9zM5 15H3V3h11v2",
    "dot": "M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
    "server": "M3 3h18v7H3zM3 14h18v7H3zM7 6.5h1m-1 11h1",
    "play": "M6 4l13 8-13 8z",
    "pause": "M8 5v14M16 5v14",
    "speaker": "M3 9h4l5-4v14l-5-4H3z M15.5 8.5a5 5 0 0 1 0 7 M18.5 5.5a9.2 9.2 0 0 1 0 13",
    "mute": "M3 9h4l5-4v14l-5-4H3z M16 10l5 5 M16 15l5-5",
    "save": "M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4",
    "picture": "M4 4h16q1 0 1 1v14q0 1-1 1H4q-1 0-1-1V5q0-1 1-1 M3 17l5-5 3 3 5-6 5 6 M8 8a1 1 0 1 0 0.1 0",
    "chip": "M5 5h14v14H5z M9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3M2 15h3M19 9h3m-3 6h3",
}


@lru_cache(maxsize=128)
def icon(name, color):
    path = PATHS[name]
    data = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="{path}" fill="none" stroke="{color}" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as p:
        QSvgRenderer(data.encode()).render(p)
    return QIcon(pix)


def row(parent=None, gap=8):
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    return layout


def column(parent=None, gap=8):
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(gap)
    return layout


def label(text, size=14, weight=400, color=None):
    w = QLabel(text)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setStyleSheet(f"font-size:{size}px; font-weight:{weight};" + (f"color:{color};" if color else ""))
    return w


def badge(text, bg, color):
    w = label(text, 12, 600, color)
    w.setStyleSheet(w.styleSheet() + f"background:{bg}; padding:3px 9px; border-radius:7px;")
    w.setFixedHeight(24)
    w.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return w


def button(title, fn, kind="", glyph=None, color="#637582", tip=""):
    w = QPushButton(("  " if glyph and title else "") + title)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        w.setProperty("kind", kind)
    if glyph:
        w.setIcon(icon(glyph, "#ffffff" if kind == "primary" else color))
        w.setIconSize(QSize(18, 18))
    if tip:
        w.setToolTip(tip)
        w.setAccessibleName(tip)
    if not title:
        w.setFixedSize(36, 36)
        w.setStyleSheet("padding:0;")
    w.clicked.connect(lambda checked=False: fn())
    return w


class ThemeSelector(QFrame):
    """The monitor icon always means follow system, regardless of today's colours."""

    choices = (
        ("light", "白天模式", "sun"),
        ("dark", "夜间模式", "moon"),
        ("system", "跟随系统设置", "pc"),
    )

    def __init__(self, preference, effective, c, select, *, compact=False):
        super().__init__()
        self.setObjectName("themeSelector")
        self.setAccessibleName("界面主题")
        self.setFixedHeight(36 if compact else 38)
        self.group = QButtonGroup(self)
        self.buttons = {}
        layout = row(self, 2)
        layout.setContentsMargins(3, 3, 3, 3)
        self.setStyleSheet(
            "QFrame#themeSelector {background:%(base)s; border:1px solid %(line)s; border-radius:10px;}"
            "QFrame#themeSelector QPushButton {background:transparent; color:%(dim)s; padding:0;"
            "border:1px solid transparent; border-radius:7px; min-height:26px; font-size:13px; font-weight:500;}"
            "QFrame#themeSelector QPushButton:hover {background:%(hover)s; color:%(ink)s;}"
            "QFrame#themeSelector QPushButton:checked {background:%(pale)s; color:%(strong)s; font-weight:600;}"
            "QFrame#themeSelector QPushButton:focus {border-color:%(green)s;}"
            % dict(c, base=c["card" if compact else "bg"])
        )
        current = "夜间" if effective == "dark" else "白天"
        for i, (mode, title, glyph) in enumerate(self.choices):
            item = QPushButton("" if compact else title)
            item.setObjectName("theme_" + mode)
            item.setCursor(Qt.CursorShape.PointingHandCursor)
            item.setAccessibleName(title)
            item.setCheckable(True)
            item.setChecked(preference == mode)
            if compact:
                item.setFixedSize(30, 28)
                item.setIcon(icon(glyph, c["strong" if preference == mode else "dim"]))
                item.setIconSize(QSize(18, 18))
            else:
                item.setFixedSize(99 if mode == "system" else 72, 30)
            hint = title
            if mode == "system" and preference == mode:
                hint += f" · 当前为{current}模式"
            item.setToolTip(hint)
            item.clicked.connect(lambda checked, key=mode: select(key))
            self.buttons[mode] = item
            self.group.addButton(item, i)
            layout.addWidget(item)


class Dropdown(QComboBox):
    def __init__(self, c):
        super().__init__()
        self.chevron = icon("down", c["dim"])
        self.setStyleSheet(
            "QComboBox::drop-down {border:none;width:28px;}"
            "QComboBox::down-arrow {image:none; width:0; height:0;}"
        )

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as p:
            self.chevron.paint(p, self.width() - 27, (self.height() - 16) // 2, 16, 16)


def panel(margin=20, gap=14):
    frame = QFrame()
    frame.setObjectName("panel")
    layout = column(frame, gap)
    layout.setContentsMargins(margin, margin, margin, margin)
    return frame, layout


def line():
    frame = QFrame()
    frame.setObjectName("hairline")
    frame.setFixedHeight(1)
    return frame


def text(p, rect, s, color, size=14, weight=400, right=False):
    font = QFont(p.font())
    font.setPixelSize(size)
    font.setWeight(QFont.Weight(weight))
    p.setFont(font)
    p.setPen(QColor(color))
    flags = Qt.AlignmentFlag.AlignVCenter | (
        Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignLeft
    )
    p.drawText(rect, flags, QFontMetrics(font).elidedText(s, Qt.TextElideMode.ElideRight, int(rect.width())))


@lru_cache(maxsize=2)
def wallpaper(night):
    return QPixmap(str(BUNDLED_ROOT / "assets" / ("night.png" if night else "morning.png")))


class Landscape(QWidget):
    def __init__(self, night):
        super().__init__()
        self.night = night
        self.setFixedHeight(155)
        self.bird = Bird(self)
        self.bird.moonlight = 0.76 if night else 0.0
        self.bird.setAccessibleDescription("右键查看放大的动作预览")
        self.title, self.subtitle = "", ""
        self.kicker = "实时监控"

    def resizeEvent(self, event):
        self.bird.setGeometry(self.width() - 267, -1, 264, 155)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
            w, h = self.width(), self.height()
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()), 16, 16)
            p.setClipPath(path)
            pix = wallpaper(self.night)
            bg = QColor("#10283e" if self.night else "#084738")
            p.fillRect(self.rect(), bg)
            if not pix.isNull():
                span = min(pix.height(), pix.width() * h / w * 1.26)
                y = (pix.height() - span) * 0.51
                p.drawPixmap(QRectF(self.rect()), pix, QRectF(0, y, pix.width(), span))
            grad = QLinearGradient(0, 0, w, 0)
            for x, a in ((0, 208), (0.29, 169), (0.62, 0)):
                bg.setAlpha(a)
                grad.setColorAt(x, bg)
            p.fillRect(self.rect(), grad)
            text(p, QRectF(27, 25, w - 120, 23), self.kicker, "#c3efe2", 13, 600)
            text(p, QRectF(25, 47, w - 130, 49), self.title, "#ffffff", 31, 700)
            text(p, QRectF(27, 103, w - 193, 26), self.subtitle, "#f1fcfa", 14, 500)


class Toggle(QAbstractButton):
    def __init__(self, on, colors, action, name):
        super().__init__()
        self.setAccessibleName(name)
        self.c = colors
        self.setCheckable(True)
        self.setChecked(on)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(44, 26)
        self.clicked.connect(action)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            if not self.isEnabled():
                p.setOpacity(0.42)
            p.setBrush(QColor(self.c["green"] if self.isChecked() else self.c["dim"]))
            p.drawRoundedRect(QRectF(1, 2, 42, 22), 11, 11)
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(32 if self.isChecked() else 12, 13), 8, 8)
            if self.hasFocus():
                p.setPen(QPen(QColor(self.c["green"]), 1))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(0.5, 0.5, 43, 25), 12, 12)


def mem(value):
    return "—" if value is None else f"{value/1024:.1f}"


class ServerButton(QPushButton):
    """One click target with an elided name and a right-aligned GPU count."""

    def __init__(self, name, colors, action):
        super().__init__()
        self.name, self.c = name, colors
        self.setProperty("kind", "nav")
        self.setCheckable(True)
        self.setFixedSize(159, 40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(18, 18))
        self.setStyleSheet("QPushButton {padding:9px 10px;}")
        self.count = label("", 13, 600)
        self.count.setParent(self)
        self.count.setObjectName("gpuUsage")
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.count.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.clicked.connect(lambda checked=False: action())

    def set_snapshot(self, enabled, status, failed=False):
        if not enabled:
            value, hint, dot, bg, fg = "停用", "已停用", "dim", "hover", "dim"
        elif failed:
            value, hint, dot, bg, fg = "离线", "本次查询失败", "bad", "blush", "bad"
        elif status is None:
            value, hint, dot, bg, fg = "…", "正在连接", "warn", "soft", "warn"
        else:
            total = len(status.gpus)
            busy = len(status.busy_indices)
            free = len(status.idle_indices)
            unknown = len(status.unknown_indices)
            hint = f"使用中 {busy} 张，空闲 {free} 张，共 {total} 张"
            if unknown or not total or not status.processes_complete:
                value = f"?/{total}" if total else "—"
                hint += f"（{unknown} 张状态未知）" if unknown else "（数据不完整）"
                dot, bg, fg = "warn", "soft", "warn"
            else:
                value = f"{busy}/{total}"
                hint += " · 使用中 / 总数"
                dot = "green"
                bg, fg = ("pale", "strong") if free else ("info", "blue")
        self.count.setText(value)
        self.count.setStyleSheet(
            f"color:{self.c[fg]};background:{self.c[bg]};"
            "border-radius:7px;font-size:13px;font-weight:600;padding:0px;"
        )
        width = max(38, self.count.fontMetrics().horizontalAdvance(value) + 14)
        self.count.setGeometry(self.width() - width - 9, 9, width, 22)
        self.setIcon(icon("dot", self.c[dot]))
        name = self.fontMetrics().elidedText(self.name, Qt.TextElideMode.ElideRight, self.width() - width - 50)
        self.setText("  " + name.replace("&", "&&"))
        self.setToolTip(f"{self.name} · {hint}")
        self.setAccessibleName(f"{self.name}，{hint}")


class GpuCard(QAbstractButton):
    def __init__(self, server, gpu, status, colors, action, idle_note="", *, grouped=False):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.grouped = grouped
        self.followed = bool(server.idle_gpus and gpu.index in server.idle_gpus)
        self.setFixedHeight(174 if grouped else 194)
        self.setMinimumWidth(193)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.c, self.g = colors, gpu
        self.name = server.name
        self.model = (gpu.name or "NVIDIA GPU").removeprefix("NVIDIA ").removeprefix("GeForce ")
        self.idle = gpu.index in status.idle_indices
        self.unknown = gpu.index in status.unknown_indices
        self.state = "未知" if self.unknown else "空闲" if self.idle else "使用中"
        procs = status.processes_for_gpu(gpu)
        owners = list(dict.fromkeys(p.user or "未知用户" for p in procs))
        self.owner = (
            "、".join(owners) + f"  ·  {len(procs)} 个进程"
            if procs
            else "进程信息不完整" if not status.processes_complete else "无计算进程"
        )
        self.muted = not procs
        self.note = idle_note if self.idle else ""
        if self.idle and server.idle_gpus and not self.followed:
            self.note = "未关注这张卡"
        if self.note:
            self.owner = self.note
        self.setToolTip(
            f"{self.name} / GPU {gpu.index} · {gpu.name or ''}\n{self.owner}\n点击查看显卡和进程详情"
        )
        self.setAccessibleName(
            f"{self.name} GPU {gpu.index} {self.state} {self.owner}" + (" 已关注" if self.followed else "")
        )
        if self.followed:
            self.setToolTip(self.toolTip() + "\n已关注这张显卡的空闲状态")
        self.clicked.connect(action)

    def enterEvent(self, event):
        self.update()

    def leaveEvent(self, event):
        self.update()

    def paintEvent(self, event):
        g, c, w = self.g, self.c, self.width()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(QColor(c["hover" if self.isDown() else "card"]))
            accent = self.underMouse() or self.hasFocus()
            p.setPen(QPen(QColor(c["green" if accent else "line"]), 1.4 if accent else 1.0))
            p.drawRoundedRect(QRectF(0.8, 0.8, w - 1.6, self.height() - 1.6), 14, 14)
            title = f"GPU {g.index}"
            text(p, QRectF(16, 8 if self.grouped else 11, 85, 27), title, c["ink"], 17, 700)
            if self.followed and g.index < 100:
                icon("bell", c["strong"]).paint(
                    p, 79 if g.index < 10 else 89, 14 if self.grouped else 17, 15, 15
                )
            tint, fg = (
                ("soft", "warn") if self.unknown else ("pale", "strong") if self.idle else ("info", "blue")
            )
            pill = 57 if self.state == "使用中" else 46
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c[tint]))
            pill_y = 11 if self.grouped else 14
            p.drawRoundedRect(QRectF(w - pill - 15, pill_y, pill, 23), 7, 7)
            text(p, QRectF(w - pill - 5, pill_y, pill - 5, 23), self.state, c[fg], 12, 600)
            # Keep the machine visible when its section title scrolls out.
            model = f"{self.name}  ·  {self.model}"
            text(p, QRectF(16, 32 if self.grouped else 39, w - 28, 22), model, c["dim"], 12)
            util, used, total = g.utilization_gpu, g.memory_used_mb, g.memory_total_mb
            for y, name, val, fraction, hue in (
                (
                    56 if self.grouped else 69,
                    "利用率",
                    "—" if util is None else f"{util}%",
                    (util or 0) / 100,
                    "green",
                ),
                (
                    92 if self.grouped else 109,
                    "显存",
                    f"{mem(used)} / {mem(total)} GiB",
                    (used or 0) / total if total else 0,
                    "blue",
                ),
            ):
                text(p, QRectF(16, y, 48, 20), name, c["dim"], 12)
                text(p, QRectF(61, y, w - 77, 20), val, c["ink"], 13, 600, True)
                p.setPen(Qt.PenStyle.NoPen)
                for f, col in ((1, "track"), (fraction, hue)):
                    if f > 0:
                        p.setBrush(QColor(c[col]))
                        p.drawRoundedRect(QRectF(16, y + 24, max(3, (w - 32) * min(1, f)), 5), 2.5, 2.5)
            p.translate(0, self.height() - 194)
            p.fillRect(QRectF(16, 151, w - 32, 1), QColor(c["line"]))
            tint = "strong" if self.note.startswith("空闲 ") else "dim" if self.muted else "ink"
            icon("bell" if self.note else "user", c[tint] if self.note else c["dim"]).paint(p, 15, 165, 15, 15)
            text(p, QRectF(36, 158, w - 67, 29), self.owner, c[tint], 12, 500)
            icon("next", c["strong" if accent else "dim"]).paint(p, w - 30, 164, 16, 16)
