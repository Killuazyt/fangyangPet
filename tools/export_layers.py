"""Export the running model as layered PSDs and registered transparent PNGs."""

from __future__ import annotations

from dataclasses import asdict, replace
import json
import os
from pathlib import Path
from struct import pack
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QRect, QRectF
from PySide6.QtGui import QGuiApplication, QImage, QPainter
from gpu_rowlet.motion import Animator, Pose, pose_at
from gpu_rowlet.rowlet_model import LAYERS, WIDTH, HEIGHT, draw

OUT = ROOT / "preview" / "v2_4"
W, H = int(WIDTH), int(HEIGHT)


def gesture(action, frame_no):
    """Keep the exported key pose consistent with interactive playback."""
    actor = Animator()
    actor.play(action, 0)
    for i in range(frame_no + 1):
        actor.step(i / 50)
    return actor.pose


POSES = {
    "neutral": Pose(),
    "wave": pose_at(0.52, joy=1.0),
    "flight": pose_at(0.02, flying=1.0, direction=-0.32),
    "doze": pose_at(1.2, sleep=1.0),
    "dream": pose_at(1.28, sleep=1.0, recline=1.0),
    "pat": pose_at(0.55, stroking=1.0),
    "listen": pose_at(0.94, worry=1.0),
    "report": gesture("report", 32),
    "stretch": gesture("stretch", 66),
    "hop": gesture("hop", 25),
    "snuggle": gesture("snuggle", 40),
}


def frame(pose, name=None):
    canvas = QImage(W, H, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(0)
    with QPainter(canvas) as p:
        draw(p, QRectF(canvas.rect()), pose, layer=name, shadow=bool(name))
    return canvas.convertToFormat(QImage.Format.Format_RGBA8888)


def bounds(frame):
    # Read the alpha plane to retain even faint reflections at the extremities.
    box = Image.frombytes("L", (W, H), frame.constBits().tobytes()[3::4]).getbbox()
    if box is None:
        return None
    x, y, r, b = box
    if x <= 0 or y <= 0 or r >= W or b >= H:
        raise ValueError(f"Layer reaches canvas edge: {box}")
    return QRect(x, y, r - x, b - y)


def collect(pose):
    for name in LAYERS:
        part = frame(pose, name)
        box = bounds(part)
        visible = name != "contact"
        if box is None:
            # Include interchangeable, registered open and closed eyes.
            if name.startswith("eye"):
                alt = replace(pose, closed=0.0)
            elif name.startswith("lid"):
                alt = replace(pose, closed=1.0, joy=1.0)
            else:
                continue
            part = frame(alt, name)
            box = bounds(part)
            visible = False
        if box is None:
            raise ValueError(f"Empty layer: {name}")
        yield name, visible, box, part


def block(data):
    return pack(">I", len(data)) + data


def planar(image):
    raw = image.constBits().tobytes()
    return [raw[i::4] for i in range(4)]


def write_psd(path, composite, layers):
    # PSD v1, 8-bit planar RGB+A. Negative layer count declares merged transparency.
    # Layer records are stored from the background to the front of the scene.
    records, pixels = bytearray(), bytearray()
    for name, visible, box, frame in layers:
        x, y, w, h = box.getRect()
        records.extend(pack(">iiiiH", y, x, y + h, x + w, 4))
        channels = planar(frame.copy(box))
        for channel in (-1, 0, 1, 2):
            content = channels[channel]
            records.extend(pack(">hI", channel, len(content) + 2))
            pixels.extend(b"\0\0" + content)
        records.extend(b"8BIMnorm" + bytes((255, 0, 0 if visible else 2, 0)))
        tag = name.encode("ascii")
        title = bytes([len(tag)]) + tag
        title += bytes((-len(title)) % 4)
        records.extend(block(bytes(8) + title))
    inner = pack(">h", -len(layers)) + records + pixels
    inner += bytes(len(inner) % 2)
    with path.open("wb") as fp:
        fp.write(pack(">4sH6xHIIHH", b"8BPS", 1, 4, H, W, 8, 3))
        fp.write(bytes(8))
        fp.write(block(block(inner) + bytes(4)))
        fp.write(bytes(2))
        # In a PSD the flattened RGB preview is encoded against white; its
        # alpha plane and all the individual pixel layers stay independent.
        preview = QImage(W, H, QImage.Format.Format_RGBA8888)
        preview.fill(0xFFFFFFFF)
        with QPainter(preview) as painter:
            painter.drawImage(0, 0, composite)
        for channel in planar(preview)[:3]:
            fp.write(channel)
        fp.write(composite.constBits().tobytes()[3::4])


NOTES = """木木枭 2.4 分层素材

每个目录是一种姿势。neutral 为自然站姿，wave 为招手，flight 为飞行，
doze 为打盹，dream 为熟睡，pat 为摸头，listen 为侧耳听。
report 为报信，stretch 为伸懒腰，hop 为蹦跳，snuggle 为撒娇。
目录内的 PNG 和 PSD 统一使用 2120 × 1250 透明画布，翅膀可以完整展开。
frame.png 是无地面阴影的透明合成图。rowlet.psd 内的图层支持单独编辑。
png 文件按编号从下向上叠加即可。文件名中 hidden 表示 PSD 默认隐藏。
眼睛和闭眼弧线可以互换，隐藏两只 eye 并显示两只 lid，或者反过来。
contact 是独立的地面阴影。L 和 R 以看图者的左右为准。
layers.json 记录每张图的姿势参数、图层顺序和非透明区域坐标。
程序通过 Qt 曲线和关节实时绘制。这里提供可编辑的姿势图层，不包含 Cubism 工程。
"""


def export_pose(key, pose, z):
    folder = OUT / "layers" / key
    (folder / "png").mkdir(exist_ok=True, parents=True)
    composite = frame(pose)
    layers = list(collect(pose))
    image_path = folder / "frame.png"
    if not composite.save(str(image_path)):
        raise OSError(image_path)
    psd_path = folder / "rowlet.psd"
    write_psd(psd_path, composite, layers)
    files = [image_path, psd_path]
    info = {"width": W, "height": H, "pose": asdict(pose), "bottom_to_top": []}
    for i, (name, visible, box, part) in enumerate(layers, 1):
        path = folder / "png" / f"{i:02d}-{name}{'' if visible else '-hidden'}.png"
        if not part.save(str(path)):
            raise OSError(path)
        files.append(path)
        info["bottom_to_top"].append(
            dict(name=name, visible=visible, bounds_xywh=box.getRect(), file=path.name)
        )
    manifest = folder / "layers.json"
    manifest.write_text(json.dumps(info, indent=2), encoding="utf-8")
    for f in files + [manifest]:
        z.write(f, f.relative_to(OUT / "layers").as_posix())
    print(key, len(layers), "layers", flush=True)


def main():
    _ = QGuiApplication([])
    OUT.mkdir(exist_ok=True, parents=True)
    with ZipFile(OUT / "rowlet-layers.zip", "w", compression=ZIP_DEFLATED) as z:
        z.writestr("README.txt", NOTES.encode("utf-8-sig"))
        for key, pose in POSES.items():
            export_pose(key, pose, z)


if __name__ == "__main__":
    main()
