"""Render a seamless silent animation using the desktop's production controller."""

from __future__ import annotations

from dataclasses import fields
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPixmap

from gpu_rowlet.gallery import stage_rect
from gpu_rowlet.motion import Animator, Pose, pose_at, window, smooth
from gpu_rowlet.puppet import draw_lit

OUT = ROOT / "preview" / "v2_1"
FPS, DURATION = 50, 20
W, H = 2560, 1440


def timeline(fps=FPS):
    events = iter(((0.62, "tilt"), (3.34, "wave"), (7.20, "fly"), (10.68, "dream")))
    upcoming = next(events)
    a = Animator()
    for i in range(fps * DURATION):
        t = i / fps
        if upcoming and t >= upcoming[0]:
            a.play(upcoming[1], t)
            upcoming = next(events, None)
        pose = a.step(t, petting=5.69 < t < 6.77)
        # A single continuous breathing cycle across the loop seam.
        if t > DURATION - 1.50:
            u = smooth((t - DURATION + 1.5) / 1.5)
            start = pose_at(t - DURATION)
            pose = Pose(
                **{k.name: (1.0 - u) * getattr(pose, k.name) + u * getattr(start, k.name) for k in fields(Pose)}
            )
        yield pose, window(t, 8.66, 19.71, 3.37, 2.93)


def backdrop(name):
    image = QPixmap(str(ROOT / "assets" / (name + ".png")))
    if image.isNull():
        raise FileNotFoundError(name)
    return image.scaled(W, H, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)


class Scene:
    def __init__(self):
        self.day, self.night = backdrop("meadow"), backdrop("moonlit")
        self.frame = QImage(W, H, QImage.Format.Format_RGB32)
        self.bounds = stage_rect(QRectF(self.frame.rect())).toAlignedRect()
        self.actor = QImage(self.bounds.size(), QImage.Format.Format_ARGB32_Premultiplied)

    def render(self, pose, light):
        self.actor.fill(0)
        with QPainter(self.actor) as p:
            draw_lit(p, QRectF(self.actor.rect()), pose, light)
        with QPainter(self.frame) as p:
            if light < 1.0:
                p.drawPixmap(0, 0, self.day)
            if light > 0.0:
                p.setOpacity(light)
                p.drawPixmap(0, 0, self.night)
                p.setOpacity(1.0)
            p.drawImage(self.bounds, self.actor)
        return self.frame


def main():
    _ = QGuiApplication([])
    OUT.mkdir(exist_ok=True, parents=True)
    scene = Scene()
    base = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    cmd = base + [
        "-f",
        "rawvideo",
        "-pixel_format",
        "bgra",
        "-video_size",
        f"{W}x{H}",
        "-framerate",
        str(FPS),
        "-i",
        "pipe:0",
        "-vf",
        "scale=1600:900:flags=lanczos:out_color_matrix=bt709",
        "-an",
        "-c:v",
        "libx264",
        "-crf",
        "15",
        "-threads",
        "4",
        "-pix_fmt",
        "yuv420p",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-movflags",
        "+faststart",
        str(OUT / "rowlet.mp4"),
    ]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as process:
        for i, (pose, night) in enumerate(timeline()):
            img = scene.render(pose, night)
            if i in (0, 193, 295, 428, 569, 669):
                img.scaled(
                    960, 540, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
                ).save(str(OUT / f"shot_{i:04}.png"))
            process.stdin.write(img.constBits())
        process.stdin.close()
        if process.wait():
            raise SystemExit("Video encode failed")
    subprocess.run(
        base
        + [
            "-i",
            str(OUT / "rowlet.mp4"),
            "-t",
            "7.16",
            "-filter_complex",
            "fps=20,scale=512:288:flags=lanczos,split[m][n];[m]palettegen=stats_mode=full[p];"
            "[n][p]paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle",
            "-loop",
            "0",
            str(OUT / "rowlet.gif"),
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
