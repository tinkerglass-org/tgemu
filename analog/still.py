# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fields for analog/native/bench.c from a picture or drawn, and pictures from what it wrote."""

import pathlib

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FIELD = np.dtype([("y", "u1", (288, 720)), ("cb", "u1", (288, 360)), ("cr", "u1", (288, 360))])
ROW = (
    "t",
    "field",
    "luma",
    "clicks",
    "colour",
    "colour_seen",
    "clear",
    "noise",
    "on_time",
    "weak",
    "locked",
    "cn",
    "dbm",
    "metres",
    "wall",
    "null",
    "gain",
    "height",
    "pal",
    "shift",
)


def ycc(rgb):
    """Video range Y, Cb, Cr of an RGB picture, 8 bits (Rec. 601, a composite camera's)."""
    x = np.asarray(rgb, np.float32)
    y = 0.299 * x[..., 0] + 0.587 * x[..., 1] + 0.114 * x[..., 2]
    return 16 + y * 219 / 255, 128 + (x[..., 2] - y) * (0.564 * 224 / 255), 128 + (x[..., 0] - y) * (0.713 * 224 / 255)


def fields(rgb, pal=False):
    """The two fields of one still picture; each row is the mean of two, as a camera's sensor reads them."""
    rows = 288 if pal else 243
    x = np.asarray(Image.fromarray(np.asarray(rgb)).convert("RGB").resize((720, 2 * rows), Image.Resampling.LANCZOS))
    out = np.zeros(2, FIELD)
    for i, plane in enumerate(ycc(x)):
        full = np.vstack([plane, plane[-1:]])
        for f in (0, 1):
            two = (full[f : f + 2 * rows : 2] + full[np.minimum(np.arange(f, f + 2 * rows, 2) + 1, 2 * rows)]) / 2
            name = list(FIELD.fields or ())[i]
            out[f][name][:rows] = np.clip(two if i == 0 else (two[:, ::2] + two[:, 1::2]) / 2, 0, 255)
    return out


def card():
    """Bars, a ramp, fine lines, text as a flight controller writes it, a face-like patch of soft colour."""
    im = Image.new("RGB", (1440, 1080), (90, 110, 130))
    d = ImageDraw.Draw(im)
    for i, c in enumerate(((191, 191, 191), (191, 191, 0), (0, 191, 191), (0, 191, 0), (191, 0, 191), (191, 0, 0), (0, 0, 191))):
        d.rectangle((i * 206, 0, i * 206 + 206, 330), fill=c)
    for x in range(1440):
        d.line((x, 330, x, 470), fill=(x * 255 // 1440,) * 3)
    for k, step in enumerate((24, 16, 12, 9, 7)):
        for x in range(60 + k * 270, 290 + k * 270, step):
            d.rectangle((x, 490, x + step // 2 - 1, 640), fill=(230, 230, 230))
    font = ImageFont.load_default(56)
    d.text((80, 690), "CHANNEL R2   ACRO   01:23", fill="white", stroke_fill="black", stroke_width=5, font=font)
    for r in range(180, 0, -2):
        d.ellipse((1080 - r, 880 - r, 1080 + r, 880 + r), fill=(230 - r // 2, 150 - r // 3, 110 - r // 4))
    d.rectangle((80, 820, 700, 1040), fill=(12, 12, 12))
    d.rectangle((400, 860, 660, 1000), fill=(245, 245, 245))
    return im


def nv12(path, w=1440, h=1080):
    """A picture as the panel gets it (Rec. 709, video range)."""
    data = np.fromfile(path, np.uint8)
    y = data[: w * h].reshape(h, w).astype(np.float32)
    c = data[w * h :].reshape(h // 2, w // 2, 2).repeat(2, 0).repeat(2, 1).astype(np.float32) - 128
    y = (y - 16) * 255 / 219
    r, g, b = y + 1.793 * c[..., 1], y - 0.213 * c[..., 0] - 0.533 * c[..., 1], y + 2.112 * c[..., 0]
    return Image.fromarray(np.clip(np.stack([r, g, b], -1), 0, 255).astype(np.uint8))


def rows(folder):
    return np.fromfile(pathlib.Path(folder) / "fields.bin", np.float32).reshape(-1, len(ROW)).view([(n, "f4") for n in ROW])[:, 0]


def lines(folder):
    names = [(n, "f4") for n in ("field", "line", "truth", "phase")]
    return np.fromfile(pathlib.Path(folder) / "lines.bin", np.float32).reshape(-1, 4).view(names)[:, 0]
