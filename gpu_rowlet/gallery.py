"""Inspect the same animated model in a larger, optional preview window."""

from __future__ import annotations

import sys

from PySide6.QtCore import QIODevice, QRectF, QSaveFile, Qt
from PySide6.QtGui import QIcon, QColor, QImage, QKeySequence, QPainter, QPainterPath, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QGridLayout,
    QMessageBox,
    QWidget,
)

from .config import BUNDLED_ROOT
from .effects import Effects
from .motion import ACTIONS, Pose
from .puppet import Bird, icon_image
from .rowlet_model import WIDTH, HEIGHT, draw
from .theme import apply_theme, colors, resolve_theme, title_bar
from .widgets import button, column, icon, label, row


def save_pose(path, pose: Pose):
    """Export a transparent still without the painted stage or contact shadow."""
    image = QImage(int(WIDTH), int(HEIGHT), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    with QPainter(image) as painter:
        draw(painter, QRectF(image.rect()), pose, shadow=False)
    output = QSaveFile(str(path))
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(output.errorString())
    if not image.save(output, "PNG"):
        output.cancelWriting()
        raise OSError("写入 PNG 文件失败")
    if not output.commit():
        raise OSError(output.errorString())


def stage_rect(bounds):
    """Keep the toes inside the sunlit grass across window sizes."""
    h = min(bounds.height() * 0.912, bounds.width() * HEIGHT / WIDTH)
    w = h * WIDTH / HEIGHT
    return QRectF(bounds.center().x() - 0.5 * w, bounds.top() + 0.85 * bounds.height() - 0.933 * h, w, h)


def draw_stage(p, bounds, background, plain):
    p.fillRect(bounds, plain)
    if not background.isNull():
        ratio = bounds.width() / max(1, bounds.height())
        w = min(float(background.width()), background.height() * ratio)
        h = min(float(background.height()), background.width() / ratio)
        src = QRectF((background.width() - w) * 0.50, (background.height() - h) * 0.852, w, h)
        p.drawPixmap(bounds, background, src)


class Stage(QWidget):
    def __init__(self, c):
        super().__init__()
        self.c = c
        self.art = QPixmap()
        self.bird = Bird(self)
        self.setMinimumHeight(216)
        self.setAccessibleName("木木枭互动区")

    def backdrop(self, scene):
        self.art = QPixmap(str(BUNDLED_ROOT / "assets" / f"{scene}.png")) if scene else QPixmap()
        self.bird.moonlight = 1.0 if scene == "moonlit" else 0.0
        self.bird.update()
        self.update()

    def resizeEvent(self, event):
        self.bird.setGeometry(stage_rect(QRectF(self.rect())).toAlignedRect())

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            area = QRectF(self.rect())
            clip = QPainterPath()
            clip.addRoundedRect(area, 16, 16)
            p.setClipPath(clip)
            draw_stage(p, area, self.art, QColor(self.c["card"]))


class Gallery(QDialog):
    """A quiet stage for trying individual gestures. Does not touch the fleet."""

    def __init__(self, parent=None, theme="light"):
        super().__init__(parent)
        self.setWindowTitle("木木枭  ·  动作预览")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setWindowIcon(QIcon(QPixmap.fromImage(icon_image())))
        self.setSizeGripEnabled(True)
        self.theme = resolve_theme(theme)
        self.c = c = colors(self.theme)
        self.effects = getattr(parent, "effects", None) or Effects(self)
        self.muted = False
        rect = self.screen().availableGeometry()
        self.resize(min(rect.width() - 48, 774), min(rect.height() - 80, 598))
        self.setMinimumSize(588, 436)
        outer = column(self, 15)
        outer.setContentsMargins(22, 17, 22, 17)
        header = row(gap=12)
        header.addWidget(label("木木枭", 22, 700))
        self.hint = label("单击招手，长按摸头", 13, 400, c["dim"])
        header.addWidget(self.hint)
        header.addStretch()
        outer.addLayout(header)
        self.stage = Stage(c)
        self.bird = self.stage.bird
        self.bird.gesture.connect(self.cue)
        self.speaker = button("", self.toggle_sound, "flat", "speaker", c["dim"])
        self.speaker.setAutoDefault(False)
        self.sync_sound()
        header.addWidget(self.speaker)
        self.background = QButtonGroup(self)
        self.background.setExclusive(True)
        controls = row(gap=2)
        for i, (name, title, glyph) in enumerate(
            (("meadow", "晨光", "sun"), ("moonlit", "月夜", "moon"), (None, "纯色", "picture"))
        ):
            tab = button("", lambda n=name: self.stage.backdrop(n), "flat", glyph, c["dim"], title + "背景")
            tab.setCheckable(True)
            tab.setAutoDefault(False)
            controls.addWidget(tab)
            self.background.addButton(tab, i)
        header.addLayout(controls)
        self.background.button(int(self.theme == "dark")).click()
        outer.addWidget(self.stage, 1)
        self.choices = QButtonGroup(self)
        self.choices.setExclusive(True)
        self.tabs = {}
        footer = row(gap=12)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        footer.addLayout(grid, 1)
        for i, (key, title) in enumerate([(None, "自然")] + [(k, v[0]) for k, v in ACTIONS.items()]):
            w = button(title, lambda k=key: self.play(k), "flat")
            w.setCheckable(True)
            w.setAutoDefault(False)
            self.choices.addButton(w, i)
            self.tabs[key] = w
            grid.addWidget(w, i // 5, i % 5)
            grid.setColumnStretch(i % 5, 1)
        self.tabs[None].setChecked(True)
        self.bird.actionChanged.connect(self.select)
        tools = column(gap=4)
        self.pause = button("暂停", self.toggle_pause, "", "pause", c["dim"], "暂停动作（空格）")
        self.pause.setAutoDefault(False)
        tools.addWidget(self.pause)
        self.paused = False
        self.capture = button("保存 PNG", self.save, "", "save", c["dim"], "将当前姿势保存为透明 PNG")
        self.capture.setAutoDefault(False)
        tools.addWidget(self.capture)
        footer.addLayout(tools)
        outer.addLayout(footer)
        self.shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.shortcut.activated.connect(self.toggle_pause)

    def showEvent(self, event):
        self.select(None)
        self.sync_sound()
        self.set_paused(False)
        super().showEvent(event)
        title_bar(self, self.theme)

    def restyle(self, theme):
        # Keep a selected custom backdrop, a paused pose and the volume state.
        use_default = self.background.checkedId() == int(self.theme == "dark")
        self.theme = theme
        self.c = self.stage.c = c = colors(theme)
        self.hint.setStyleSheet(f"font-size:13px; color:{c['dim']};")
        for index, glyph in enumerate(("sun", "moon", "picture")):
            self.background.button(index).setIcon(icon(glyph, c["dim"]))
        self.pause.setIcon(icon("play" if self.paused else "pause", c["dim"]))
        self.capture.setIcon(icon("save", c["dim"]))
        if use_default:
            self.background.button(int(theme == "dark")).click()
        self.stage.update()
        self.sync_sound()
        title_bar(self, theme)

    def hideEvent(self, event):
        self.effects.stop(channel="gallery")
        super().hideEvent(event)

    def sync_sound(self):
        on = self.effects.audible and not self.muted
        self.speaker.setIcon(icon("speaker" if on else "mute", self.c["strong" if on else "dim"]))
        self.speaker.setEnabled(self.effects.audible)
        if self.effects.audible:
            hint = "静音动作预览" if on else "开启预览音效"
        elif self.effects.quiet:
            hint = "免打扰期间保持安静"
        else:
            hint = "预览音效不可用，请检查偏好设置和声音设备"
        self.speaker.setToolTip(hint)
        self.speaker.setAccessibleName(hint)

    def toggle_sound(self):
        self.muted = not self.muted
        if self.muted:
            self.effects.stop(channel="gallery")
        self.sync_sound()

    def cue(self, action):
        if not self.muted:
            self.effects.cue(action, channel="gallery")

    def select(self, action):
        self.tabs[action].setChecked(True)

    def play(self, action):
        self.set_paused(False)
        self.effects.stop(channel="gallery")
        self.bird.play(action)
        self.cue(action)

    def toggle_pause(self):
        self.set_paused(not self.paused)

    def set_paused(self, paused):
        self.paused = paused
        if paused:
            self.effects.stop(channel="gallery")
        self.bird.freeze(paused)
        self.pause.setText("  继续" if paused else "  暂停")
        self.pause.setIcon(icon("play" if paused else "pause", self.c["dim"]))
        self.pause.setToolTip("继续动作（空格）" if paused else "暂停动作（空格）")
        self.pause.setAccessibleName(self.pause.toolTip())

    def save(self):
        was = self.paused
        self.set_paused(True)
        pose = self.bird.animator.pose
        try:
            dest, _ = QFileDialog.getSaveFileName(
                self, "保存透明背景的木木枭", "木木枭.png", "PNG 图像 (*.png)"
            )
            if dest:
                save_pose(dest, pose)
        except OSError as exc:
            QMessageBox.warning(self, "无法保存", str(exc))
        finally:
            self.set_paused(was)


def run_gallery():
    """Open artwork only, without loading a config or starting a monitor."""
    app = QApplication(sys.argv[:1])
    app.setApplicationName("放羊")
    app.setStyle("Fusion")
    apply_theme(app, "light")
    gallery = Gallery()
    app.setWindowIcon(gallery.windowIcon())
    gallery.show()
    return app.exec()
