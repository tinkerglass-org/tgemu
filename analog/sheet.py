# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pictures side by side with a word over each: python -m analog.sheet OUT.jpg WIDTH COLUMNS 'word=FILE' ...

FILE: .nv12, a picture, or fields@SECONDS of a flight.
"""

import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from analog import still


def load(path):
    if "@" not in path:
        return still.nv12(path) if path.endswith(".nv12") else Image.open(path).convert("RGB")
    file, at = path.split("@")
    every = 0.02 if "pal" in file else 0.0166833
    f = np.memmap(file, still.FIELD, "r")[int(float(at) / every)]
    y, cb, cr = f["y"].astype(np.float32), f["cb"].repeat(2, 1).astype(np.float32) - 128, f["cr"].repeat(2, 1).astype(np.float32) - 128
    y = 1.164 * (y - 16)
    rgb = np.stack([y + 1.596 * cr, y - 0.392 * cb - 0.813 * cr, y + 2.017 * cb], -1)[: 288 if "pal" in file else 243]
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))


def sheet(out, width, columns, items):
    height, bar, gap = width * 3 // 4, 30, 6
    rows = -(-len(items) // columns)
    whole = Image.new("RGB", (columns * (width + gap) - gap, rows * (height + bar + gap) - gap), (15, 23, 32))
    d, font = ImageDraw.Draw(whole), ImageFont.load_default(19)
    for i, (word, image) in enumerate(items):
        x, y = i % columns * (width + gap), i // columns * (height + bar + gap)
        d.text((x + 6, y + 4), word, fill=(230, 237, 243), font=font)
        whole.paste(image.resize((width, height), Image.Resampling.LANCZOS), (x, y + bar))
    whole.save(out, quality=88)


def main():
    out, width, columns, *items = sys.argv[1:]
    sheet(out, int(width), int(columns), [(w, load(f)) for w, f in (item.rsplit("=", 1) for item in items)])


if __name__ == "__main__":
    main()
