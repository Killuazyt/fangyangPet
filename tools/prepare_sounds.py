"""Cut and level the two original, user-private Sound takes into small PCM effects.

Input takes are never embedded in the program; distribution needs only the
finished assets/sound/*.wav files. Requires ffmpeg on PATH for the editor.
"""

from __future__ import annotations

import argparse
from array import array
import math
from pathlib import Path
import subprocess
import wave

RATE = 24000
CUTS = (
    # key, source, start and end, target RMS and peak limit in dBFS
    ("notice", 0, 0.055, 1.165, -20, -7.5),
    ("answer", 0, 1.675, 1.965, -23, -10),
    ("coo", 0, 3.320, 4.280, -22, -8),
    ("drowsy", 0, 5.130, 5.830, -23, -10),
    ("flight", 1, 0.140, 0.938, -26, -9),
    ("settle", 1, 1.787, 2.322, -29, -12),
    ("ruffle", 1, 3.534, 4.640, -27, -11),
)


def decode(path, highpass):
    stream = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-af",
            f"highpass=f={highpass}:p=2,lowpass=f=8500:p=2",
            "-ar",
            str(RATE),
            "-ac",
            "1",
            "-f",
            "f32le",
            "-",
        ]
    )
    return array("f", stream)


def write(path, samples):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setframerate(RATE)
        out.setsampwidth(2)
        out.writeframes(array("h", (round(s * 32767) for s in samples)).tobytes())


def edit(sources, folder, preview):
    folder.mkdir(parents=True, exist_ok=True)
    audio = [decode(path, freq) for path, freq in zip(sources, (150, 540))]
    combined = []
    for key, source, start, end, rms, peak in CUTS:
        region = audio[source][round(start * RATE) : round(end * RATE)]
        assert len(region) == round((end - start) * RATE)
        # Half-cosine fades preserve the natural transients and avoid clicks.
        for i in range(len(region)):
            a = min(1.0, i / (RATE * 0.018), (len(region) - 1 - i) / (RATE * 0.088))
            region[i] *= (1 - math.cos(math.pi * a)) * 0.5
        max_amp = max(map(abs, region))
        average = math.sqrt(sum(v * v for v in region) / len(region))
        factor = min(10 ** (peak / 20) / max_amp, 10 ** (rms / 20) / average)
        normalized = [s * factor for s in region]
        write(folder / (key + ".wav"), normalized)
        print(
            key,
            round(len(region) / RATE, 3),
            round(20 * math.log10(max_amp * factor), 1),
            round(20 * math.log10(average * factor), 1),
        )
        combined.extend(normalized)
        combined.extend([0.0] * round(0.36 * RATE))
    if preview:
        preview.parent.mkdir(parents=True, exist_ok=True)
        write(preview, combined)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("calls", type=Path)
    p.add_argument("foley", type=Path)
    p.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "assets" / "sound")
    p.add_argument("--preview", type=Path)
    args = p.parse_args()
    edit((args.calls, args.foley), args.output, args.preview)
