"""Compile the Qt portrait at Windows icon sizes, preserving transparency."""

from pathlib import Path
from struct import pack
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QByteArray, QBuffer, QIODevice
from PySide6.QtGui import QGuiApplication
from gpu_rowlet.puppet import icon_image

SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def encode():
    directory = bytearray(pack("<HHH", 0, 1, len(SIZES)))
    pixels = bytearray()
    start = 6 + 16 * len(SIZES)
    for size in SIZES:
        buf = QByteArray()
        stream = QBuffer(buf)
        stream.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon_image(size).save(stream, "PNG"):
            raise OSError("Cannot encode portrait")
        stream.close()
        directory += pack("<4BHHII", size % 256, size % 256, 0, 0, 1, 32, len(buf), start + len(pixels))
        pixels += bytes(buf)
    return directory + pixels


if __name__ == "__main__":
    app = QGuiApplication([])
    (ROOT / "assets" / "rowlet-2.1.ico").write_bytes(encode())
