"""Render the flight, actual bubble and gesture timings. No desktop capture or SSH."""

from __future__ import annotations

import argparse
from array import array
from io import BytesIO
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = "2"

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication
from gpu_rowlet.bubble import Bubble
from gpu_rowlet.effects import CUES, pcm
from gpu_rowlet.gallery import stage_rect
from gpu_rowlet.idle import IDLE_TITLE
from gpu_rowlet.motion import ACTIONS, Animator, smooth, window
from gpu_rowlet.puppet import Bird, draw_lit
from gpu_rowlet.rowlet_model import DESKTOP_SIZE
from gpu_rowlet.theme import apply_theme
from gpu_rowlet.visit import IdleVisit, flight_seconds, waypoint

FPS, WIDTH, HEIGHT = 30, 1600, 900
RATE = 24000
SECONDS = 30
FRAMES = FPS * SECONDS
CANVAS = QRect(0, 0, WIDTH, HEIGHT)
# A simulated desktop at a readable pet scale. Geometry, timing and pose
# functions are shared with the app, including the time spent at the centre.
W, H = (round(i * 1.84) for i in DESKTOP_SIZE)
LIMITS = CANVAS.adjusted(0, 0, 1 - W, 1 - H)
HOME = LIMITS.bottomRight() - QPoint(24, 22)
CENTER = LIMITS.center() + QPoint(0, min(18, H // 12))
LEAVE = 1.0
TRAVEL = flight_seconds(HOME, CENTER)
LAND = LEAVE + TRAVEL
BACK = LAND + IdleVisit.hold_seconds
HOME_AGAIN = BACK + TRAVEL
GESTURES = ((11.04, "wave"), (13.45, "hop"), (16.23, "snuggle"), (19.45, "stretch"), (23.10, "dream"))
STILLS = (0.46, 1.65, LAND + 0.64, LAND + 1.40, 5.75, BACK + 0.65, 11.76, 13.96, 17.09, 20.84, 24.40, 26.4)


def sound(path):
    # Mix only the seven original effects. No music or system audio.
    samples = array("h", [0]) * (SECONDS * RATE)
    for t, action in ((LEAVE, "lift"), (LAND, "report"), *GESTURES):
        clip, delay = CUES[action]
        first = round((t + delay / 1000) * RATE)
        with wave.open(BytesIO(pcm(clip, 84)), "rb") as src:
            notes = array("h", src.readframes(src.getnframes()))
        assert first + len(notes) < len(samples)
        assert not any(samples[first : first + len(notes)])
        samples[first : first + len(notes)] = notes
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(RATE)
        target.writeframes(samples.tobytes())


def scenery(name):
    art = QPixmap(str(ROOT / "assets" / (name + ".png")))
    if art.isNull():
        raise FileNotFoundError(name)
    return art.scaled(
        WIDTH, HEIGHT, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    )


def balloon(app):
    # Use the same fonts, line breaks, tint, and tail as an actual delivery.
    pet = Bird(desktop=True)
    pet.move(54, 174)
    bubble = Bubble(pet)
    bubble.display(IDLE_TITLE, "4卡 · GPU 0、GPU 2 已连续空闲 5 分钟", "light")
    for _ in range(3):
        app.processEvents()
    pic = bubble.grab()
    pic.setDevicePixelRatio(1)
    bubble.timer.stop()
    bubble.hide()
    pet.hide()
    return pic


def placement(t):
    for start, origin, target in ((LEAVE, HOME, CENTER), (BACK, CENTER, HOME)):
        if start <= t < start + TRAVEL:
            u = (t - start - 0.14) / (TRAVEL - 0.14)
            face = (target.x() - origin.x()) / math.hypot(target.x() - origin.x(), target.y() - origin.y())
            return waypoint(origin, target, u, LIMITS), True, face
    return (CENTER if LAND <= t < BACK else HOME), False, 0.0


def poses():
    flight = Animator()
    gallery = Animator()
    previous = None
    timeline = iter(GESTURES)
    next_action = next(timeline)
    latest = None
    for frame in range(FRAMES):
        t = frame / FPS
        if t >= LAND and (previous is None or previous < LAND):
            flight.play("report", LAND)
        position, travelling, direction = placement(t)
        bird = flight.step(t, dragging=travelling, direction=direction)
        if next_action and t >= next_action[0]:
            latest = next_action[1]
            gallery.play(latest, next_action[0])
            next_action = next(timeline, None)
        exhibit = gallery.step(t)
        yield t, position, bird, exhibit, latest
        previous = t


def font(px, weight):
    f = QFont()
    f.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Noto Sans CJK SC"])
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


def chapter(p, text, night):
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setFont(font(22, QFont.Weight.DemiBold))
    length = p.fontMetrics().horizontalAdvance(text)
    p.setBrush(QColor(12, 42, 40, 188) if not night else QColor(10, 24, 42, 193))
    p.drawRoundedRect(QRectF(38, 32, length + 70, 48), 24, 24)
    p.setBrush(QColor("#74e4b7" if not night else "#99cbff"))
    p.drawEllipse(QRectF(58, 51, 10, 10))
    p.setPen(QColor("#ffffff"))
    p.drawText(QRectF(82, 32, length + 6, 47), Qt.AlignmentFlag.AlignVCenter, text)
    p.restore()


class Renderer:
    def __init__(self, app):
        self.day = scenery("meadow")
        self.night = scenery("moonlit")
        self.bubble = balloon(app)
        self.frame = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
        self.close = stage_rect(QRectF(CANVAS)).toAlignedRect()
        self.large = QImage(self.close.size(), QImage.Format.Format_ARGB32_Premultiplied)
        self.small = QImage(W * 2, H * 2, QImage.Format.Format_ARGB32_Premultiplied)

    @staticmethod
    def actor(layer, pose, light=0):
        layer.fill(0)
        with QPainter(layer) as p:
            draw_lit(p, QRectF(layer.rect()), pose, light)
        return layer

    def render(self, t, position, bird, exhibit, latest):
        night = smooth((t - 20.64) / 3.49)
        cross = smooth((t - HOME_AGAIN - 0.28) / 0.66)
        with QPainter(self.frame) as p:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            if night < 1:
                p.drawPixmap(0, 0, self.day)
            if night:
                p.setOpacity(night)
                p.drawPixmap(0, 0, self.night)
            if cross < 1:
                p.setOpacity(1 - cross)
                p.drawImage(QRect(position.x(), position.y(), W, H), self.actor(self.small, bird))
                chapter(p, "放羊   ·   空闲报信演示", False)
                visible = window(t, LAND, BACK, 0.18, 0.15)
                if visible:
                    p.setOpacity(visible)
                    width = round(self.bubble.width() * 0.92)
                    height = round(self.bubble.height() * 0.92)
                    p.drawPixmap(
                        CENTER.x() + (W - width) // 2,
                        CENTER.y() - height + 33 + round(8 * (1 - visible)),
                        width,
                        height,
                        self.bubble,
                    )
            if cross:
                p.setOpacity(cross)
                p.drawImage(self.close, self.actor(self.large, exhibit, night))
                title = ACTIONS[latest][0] if latest else "自然"
                chapter(p, "木木枭   ·   " + title, night > 0.5)
        return self.frame


def record(encoder, renderer, folder):
    selected = {round(t * FPS): n for n, t in enumerate(STILLS)}
    sheet = QImage(3 * 480, 4 * 270, QImage.Format.Format_RGB32)
    sheet.fill(0)
    for i, tick in enumerate(poses()):
        if encoder is None and i not in selected:
            continue
        frame = renderer.render(*tick)
        if i in selected:
            j = selected[i]
            with QPainter(sheet) as p:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawImage(QRect((j % 3) * 480, (j // 3) * 270, 480, 270), frame)
        if encoder is not None:
            encoder.stdin.write(frame.constBits())
    if not sheet.save(str(folder / "flight-frames.png")):
        raise OSError("无法写入动作样张")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stills", action="store_true")
    parser.add_argument("--folder", type=Path, default=ROOT / "preview" / "v2_4")
    args = parser.parse_args()
    folder = args.folder
    folder.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setStyle("Fusion")
    if sys.platform == "win32":
        for file in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf", "seguisb.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / file))
    apply_theme(app, "light")
    renderer = Renderer(app)
    if args.stills:
        record(None, renderer, folder)
        return
    with TemporaryDirectory() as work:
        audio = Path(work) / "calls.wav"
        sound(audio)
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgra",
            "-s",
            f"{WIDTH}x{HEIGHT}",
            "-r",
            str(FPS),
            "-i",
            "pipe:0",
            "-i",
            str(audio),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-vf",
            "scale=out_color_matrix=bt709",
            "-c:v",
            "libx264",
            "-threads",
            "3",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-b:a",
            "112k",
            "-movflags",
            "+faststart",
            str(folder / "flight.mp4"),
        ]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
            record(encoder, renderer, folder)
        if encoder.returncode:
            raise RuntimeError("视频编码失败")


if __name__ == "__main__":
    main()
