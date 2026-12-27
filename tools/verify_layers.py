"""Optional release check. Run after export_layers.py in an environment with psd-tools."""

from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from PIL import Image
from psd_tools import PSDImage

OUT = Path(__file__).resolve().parents[1] / "preview" / "v2_4"


def check(folder: Path):
    info = json.loads((folder / "layers.json").read_text("utf-8"))
    doc = PSDImage.open(folder / "rowlet.psd")
    if doc.size != (info["width"], info["height"]):
        raise ValueError(f"Unexpected canvas dimensions: {folder}")
    expected_order = [(q["name"], q["visible"]) for q in info["bottom_to_top"]]
    if [(q.name, q.visible) for q in doc] != expected_order:
        raise ValueError(f"Layer names, order or visibility changed: {folder}")
    flattened = Image.new("RGBA", doc.size)
    for item in info["bottom_to_top"]:
        path = folder / "png" / item["file"]
        with Image.open(path) as part:
            x, y, w, h = item["bounds_xywh"]
            if part.size != doc.size or part.getchannel("A").getbbox() != (x, y, x + w, y + h):
                raise ValueError(f"Layer size or registration changed: {path}")
            if item["visible"]:
                flattened.alpha_composite(part)

    # Compare premultiplied pixels, so hidden RGB never counts as visible color.
    with Image.open(folder / "frame.png") as ref:
        expected = np.asarray(ref.convert("RGBa"), dtype=np.int16)
    errors = {}
    for kind, image in (
        ("preview", doc.topil()),
        ("png", flattened),
        ("redrawn", doc.composite(force=True, ignore_preview=True)),
    ):
        actual = np.asarray(image.convert("RGBa"), dtype=np.int16)
        errors[kind] = int(np.abs(actual - expected).max())
        if errors[kind] > 4:
            raise ValueError(f"{kind} does not match the Qt frame in {folder}: {errors[kind]}")
    print(folder.name, len(doc), "layers", errors)
    return ["png/" + q["file"] for q in info["bottom_to_top"]]


def main():
    with ZipFile(OUT / "rowlet-layers.zip") as z:
        failed = z.testzip()
        if failed:
            raise ValueError(f"Archive verification failed: {failed}")
        poses = [name.split("/")[0] for name in z.namelist() if name.endswith("/layers.json")]
        if set(poses) != {
            "neutral",
            "wave",
            "flight",
            "doze",
            "dream",
            "pat",
            "listen",
            "report",
            "stretch",
            "hop",
            "snuggle",
        }:
            raise ValueError("Unexpected set of poses")
        for name in poses:
            folder = OUT / "layers" / name
            layers = check(folder)
            for filename in ("rowlet.psd", "layers.json", "frame.png", *layers):
                if z.read(name + "/" + filename) != (folder / filename).read_bytes():
                    raise ValueError(f"Archive is out of date: {name}/{filename}")


if __name__ == "__main__":
    main()
