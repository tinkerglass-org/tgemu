# SPDX-License-Identifier: AGPL-3.0-or-later
"""A flight for the analog bench: out to a kilometre and back, a power loop, behind a house, round the pilot with the antenna's null
toward the drone, over the pilot. Made once into build/analog-flight/: flight.bin, phases.json, fields (what the camera saw, with a flight
controller's text).

  python -m analog.flight [pal] [dark] [bright]
"""

import json
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import gaussian_filter1d

from analog import still
from chain.paths import BIN, BUILD

SCENE = BIN / "analog/analog_scene"
OUT = BUILD / "analog-flight"
STEP = 0.004
G = 9.81
FIELD = {"ntsc": 262.5 * 227.5 / (315e6 / 88), "pal": 312.5 * 64e-6}
TILT = 25


def loss(points):
    text = "".join(f"{x} {y} {z}\n" for x, y, z in points)
    return np.array(subprocess.run([SCENE, "loss"], input=text, capture_output=True, text=True, check=True).stdout.split(), float)


def leg(azimuth, far, high):
    return np.array([far * np.sin(azimuth), far * np.cos(azimuth), high])


def clear_way():
    """The direction in which nothing stands in the way out to a kilometre."""
    far = np.linspace(30, 1000, 195)
    high = np.interp(far, [30, 200, 500, 1000], [9, 32, 62, 105])
    best = min(np.arange(0, 360, 3), key=lambda a: loss([leg(np.radians(a), f, h) for f, h in zip(far, high, strict=True)]).mean())
    return np.radians(best)


def path():
    """[(seconds, place)], and {phase: (from, to)}."""
    a = clear_way()
    house = np.array(subprocess.run([SCENE, "house", "85", "125"], capture_output=True, text=True, check=True).stdout.split(), float)
    h = np.arctan2(house[0], house[1])
    behind = np.hypot(house[0], house[1]) + np.hypot(house[3], house[4]) + 5
    points = [
        (0, leg(a, 9, 1.8)),
        (2, leg(a, 9, 1.8)),
        (5, leg(a, 30, 9)),
        (7, leg(a, 60, 14)),
        (12, leg(a, 190, 31)),
        (23, leg(a, 500, 62)),
        (40, leg(a, 985, 104)),
        (43, leg(a + 0.02, 1012, 105)),
        (46, leg(a + 0.035, 960, 104)),
        (62, leg(a + 0.04, 450, 60)),
        (71, leg(a + 0.05, 215, 36)),
    ]
    phases = {
        "near": (2, 7),
        "to 200 m": (7, 12.3),
        "to 500 m": (12.3, 23),
        "to 1000 m": (23, 40),
        "turn, 1000 m": (40, 46),
        "back": (46, 71),
    }
    # the loop: 11 m across, 15 m/s, in the direction of flight (home)
    t0, r, w, start = 72.5, 9.0, 15 / 9.0, leg(a + 0.05, 185, 34)
    to_home = -leg(a + 0.05, 1, 0)
    points.append((t0, start))
    for k in range(1, 9):
        q = k * np.pi / 4
        points.append((t0 + q / w, start + to_home * (r * np.sin(q) + 1.2 * k) + np.array([0, 0, r * (1 - np.cos(q))])))
    end = t0 + 2 * np.pi / w
    phases["power loop"] = (t0, end)
    # round to the house's side at 27 m/s
    swing = np.remainder(h - (a + 0.05) + np.pi, 2 * np.pi) - np.pi
    ways = max(2, round(abs(swing) * 150 / 27 / 2.5))
    for k in range(1, ways + 1):
        part, took = k / ways, max(2.5, abs(swing) * 150 / 27 / ways)
        points.append((end + k * took, leg(a + 0.05 + swing * part, 150 + (behind - 125) * part, 30 - 12 * part)))
    end = points[-1][0]
    points += [
        (end + 4, leg(h, behind + 2, 4.0)),
        (end + 10, leg(h + 0.02, behind, 3.6)),
        (end + 13, leg(h - 0.12, behind + 6, 14)),
        (end + 17, leg(h - 0.5, 75, 24)),
    ]
    phases["behind a house"] = (end + 3.5, end + 10.5)
    round0, turns = end + 19, 1.25
    for k in range(int(turns * 8) + 1):
        points.append((round0 + k * 1.75, leg(h - 0.75 - k * np.pi / 4, 50, 27)))
    last = round0 + int(turns * 8) * 1.75
    phases["round the pilot, banked"] = (round0, last)
    b = h - 0.75 - int(turns * 8) * np.pi / 4
    points += [
        (last + 3, leg(b - 0.5, 42, 32)),
        (last + 5.5, leg(b - 0.5, 3, 34)),
        (last + 8, -leg(b - 0.5, 40, -30)),
        (last + 11, -leg(b - 0.2, 45, -14)),
        (last + 14, -leg(b, 20, -4)),
        (last + 16, -leg(b, 14, -2)),
        (last + 18, -leg(b, 14, -2)),
    ]
    phases["over the pilot"] = (last + 4, last + 7)
    phases["landing"] = (last + 11, last + 17.5)
    return points, {k: (round(float(s), 2), round(float(e), 2)) for k, (s, e) in phases.items()}


def attitudes(t, place):
    """Body up along the thrust that this motion needs, nose where it flies."""
    v = np.gradient(place, STEP, axis=0)
    push = np.gradient(v, STEP, axis=0) + np.array([0, 0, G]) + 0.012 * v * np.linalg.norm(v, axis=1, keepdims=True)
    push = gaussian_filter1d(push, 0.05 / STEP, axis=0, mode="nearest")
    up = push / np.linalg.norm(push, axis=1, keepdims=True)
    nose, out = v[int(5 / STEP)] * [1, 1, 0], np.empty((len(t), 4))
    nose = nose / np.linalg.norm(nose)
    for i, u in enumerate(up):
        flat = v[i] * [1, 1, 0]
        speed = np.linalg.norm(flat)
        if u[2] > 0.5 and speed > 2:
            nose = nose + (flat / speed - nose) * min(1, STEP / 0.35)
        nose = nose - u * (nose @ u)
        nose /= np.linalg.norm(nose)
        m = np.stack([nose, np.cross(nose, u), -u], 1)  # front, right, down
        w = np.sqrt(max(1e-9, 1 + m[0, 0] + m[1, 1] + m[2, 2])) / 2
        if w > 0.05:
            q = np.array([w, (m[2, 1] - m[1, 2]) / 4 / w, (m[0, 2] - m[2, 0]) / 4 / w, (m[1, 0] - m[0, 1]) / 4 / w])
        else:
            j = int(np.argmax(np.diag(m)))
            a, b = (j + 1) % 3, (j + 2) % 3
            s = np.sqrt(max(1e-9, 1 + m[j, j] - m[a, a] - m[b, b])) * 2
            q = np.empty(4)
            q[0], q[1 + j], q[1 + a], q[1 + b] = (m[b, a] - m[a, b]) / s, s / 4, (m[a, j] + m[j, a]) / s, (m[b, j] + m[j, b]) / s
        out[i] = q if not i or q @ out[i - 1] > 0 else -q
    return out


def words(file, every, pal):
    """What a flight controller writes into the picture: a clock, a name, a cross. Nothing in it is read by anybody."""
    fields = np.memmap(file, still.FIELD, "r+")
    font, small = ImageFont.load_default(38), ImageFont.load_default(26)
    rows, had, mask = 288 if pal else 243, None, np.empty(0)
    for i, field in enumerate(fields):
        second = int(i * every)
        if second != had:
            had = second
            im = Image.new("LA", (720, 2 * rows), (0, 0))
            d = ImageDraw.Draw(im)
            low = 2 * rows - 74
            for at, text, f in (
                ((40, low), f"{second // 60:02}:{second % 60:02}", font),
                ((520, low), "ACRO", font),
                ((40, 34), "R2 25MW", small),
                ((300, 34), "TINKERGLASS", small),
            ):
                d.text(at, text, fill=(255, 255), stroke_fill=(0, 255), stroke_width=2, font=f)
            d.line((345, rows, 375, rows), fill=(255, 255), width=3)
            mask = np.asarray(im, np.float32)
        part = mask[i & 1 :: 2]
        alpha = part[..., 1] / 255
        field["y"][:rows] = field["y"][:rows] * (1 - alpha) + alpha * (16 + part[..., 0] * 219 / 255)
        thin = alpha[:, ::2]
        for name in ("cb", "cr"):
            field[name][:rows] = field[name][:rows] * (1 - thin) + 128 * thin
    fields.flush()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    points, phases = path()
    at, places = np.array([p[0] for p in points], float), np.array([p[1] for p in points])
    t = np.arange(0, at[-1], STEP)
    straight = np.stack([np.interp(t, at, places[:, i]) for i in range(3)], 1)
    round_corners, loop = (gaussian_filter1d(straight, sigma / STEP, axis=0, mode="nearest") for sigma in (0.8, 0.16))
    s, e = phases["power loop"]
    inside = gaussian_filter1d(((t > s - 0.1) & (t < e + 0.1)).astype(float), 0.25 / STEP)[:, None]
    smooth = inside * loop + (1 - inside) * round_corners
    np.hstack([t[:, None], smooth, attitudes(t, smooth)]).tofile(OUT / "flight.bin")
    (OUT / "phases.json").write_text(json.dumps(phases, indent=1))
    far = np.linalg.norm(smooth, axis=1)
    speed = np.linalg.norm(np.gradient(smooth, STEP, axis=0), axis=1)
    print(f"{t[-1]:.0f} s, to {far.max():.0f} m, at most {speed.max():.0f} m/s")
    for name, (s, e) in phases.items():
        some = (t >= s) & (t <= e)
        print(
            f"  {name:18s} {s:6.1f} to {e:6.1f} s, {far[some].min():5.0f} to {far[some].max():5.0f} m, "
            f"wall {loss(smooth[some][::25]).max():4.1f} dB, {speed[some].mean():.0f} m/s"
        )
    fast = speed > 38
    print("too fast at", sorted({int(x) for x in t[fast]}))
    kind = "pal" if "pal" in sys.argv else "ntsc"
    light = {"dark": 0.09, "bright": 2.6}
    name, much = next(((w, light[w]) for w in light if w in sys.argv), ("", 1.0))
    file = OUT / f"fields-{kind}{'-' if name else ''}{name}"
    subprocess.run([SCENE, OUT / "flight.bin", file, repr(FIELD[kind]), str(int(kind == "pal")), str(TILT), str(much)], check=True)
    words(file, FIELD[kind], kind == "pal")
    print(file, file.stat().st_size // still.FIELD.itemsize, "fields")


if __name__ == "__main__":
    main()
