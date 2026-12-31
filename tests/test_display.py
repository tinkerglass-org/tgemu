# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stand-ins for the goggles' display and video decoder (goggles/ui/hal.c, panel.c, vcodec.c), called as a mod calls the real ones.

Skips if the apps are not built (`./tgemu setup apps`).
"""

import itertools
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np

from apps.clips import clip, pictures_of, units, without_slice
from apps.display import Display

wrong = []


def check(name, good, detail=""):
    print(f"{'ok  ' if good else 'FAIL'} {name}{': ' + str(detail) if detail != '' else ''}", flush=True)
    if not good:
        wrong.append(name)


# ---- programs of the goggles, each a process of its own: `python -m tests.test_display NAME`


def paint(buffer, luma, chroma=128):
    pixels = np.frombuffer(buffer.pixels, np.uint8).reshape(-1, buffer.stride)
    pixels[: buffer.h], pixels[buffer.h :] = luma, chroma
    return pixels


def pushes():
    """A push 1.5 ms before a refresh and one 0.4 ms before it, 60 times each: how many refreshes later they were seen."""
    from apps import hal as h

    library = h.load()
    plane = h.Plane(library)
    buffers = [h.Buffer(library, 1920, 1080, 2048, pts=n) for n in range(4)]
    out = []
    for n in range(120):
        early = 1500 if n % 2 else 400
        plane.wait_sync()
        sync = h.now_us()
        time.sleep(max(0, 9992 - early - 60) / 1e6)
        while h.now_us() < sync + 9992 - early:
            pass
        buffer = buffers[n % 4]
        buffer.raw[0x30:0x38] = (n + 1).to_bytes(8, "little")
        plane.push(buffer)
        out.append((n + 1, early, h.now_us()))
        time.sleep(0.025)
    print(json.dumps(out), flush=True)


def syncs():
    from apps import hal as h

    plane = h.Plane(h.load(), number=int(sys.argv[2]))
    out = []
    for _ in range(300):
        plane.wait_sync()
        out.append(h.now_us())
    print(json.dumps(out), flush=True)


def crops():
    """One picture, brighter from left to right, and a part of it that moves by 2 pixels a refresh."""
    from apps import hal as h

    library = h.load()
    buffer = h.Buffer(library, 2112, 1200, 2304)
    paint(buffer, np.linspace(16, 235, 2304).astype(np.uint8))
    plane = h.Plane(library)
    plane.crop(0, 60, 1920, 1080)
    plane.push(buffer)
    plane.wait_sync()
    plane.wait_sync()
    refused = plane.crop(200, 60, 1920, 1080)
    for n in range(60):
        plane.crop(2 * n, 60, 1920, 1080)
        plane.wait_sync()
    time.sleep(0.2)
    print(json.dumps({"refused": refused}), flush=True)
    sys.stdin.read()


def eyes():
    """Side by side, one half for each eye, under a menu whose lines are 1920 long. It is killed in the 3D timing."""
    from apps import hal as h

    library = h.load()
    both = h.Buffer(library, 2560, 720, 2560)
    pixels = paint(both, 60)
    pixels[:720, 1280:] = 180
    left, right = h.Plane(library), h.Plane(library, eye=1)
    left.crop(0, 0, 1280, 720)
    right.crop(1280, 0, 1280, 720)
    menu = h.Buffer(library, 1920, 1080, 1920 * 4, form=h.BGRA)
    lines = np.frombuffer(menu.pixels, np.uint32).reshape(1080, 1920)
    lines[:], lines[:, 100:140] = 0, 0xFFFFFFFF
    menu_plane = h.Plane(library, number=5, order=2, alpha=None)
    left.timing(h.TIMING_3D)
    for one, plane in ((both, left), (both, right), (menu, menu_plane)):
        plane.push(one)
    time.sleep(0.4)
    print(json.dumps({"ready": True}), flush=True)
    sys.stdin.read()


def decoding():
    """Damaged streams: what comes back, and how far each picture is from the right one. The table of docs/display.md, row by row."""
    from apps import hal as h

    library = h.load()
    decoder = h.Decoder(library, buffers=12)
    pictures = pictures_of(pathlib.Path(sys.argv[2]).read_bytes())
    clock = [0]

    def run(these):
        out = []
        for data in these:
            if data is None:
                out.append(None)
                continue
            clock[0] += 1
            decoder.give(data, clock[0])
            took, picture = decoder.got.get(timeout=6)
            luma = np.frombuffer(picture.pixels, np.uint8).reshape(-1, 2048)[: picture.h : 8, :1920:8].copy()
            out.append((round(took), picture.field(0x50), luma, picture.field(0x40)))
            decoder.take_back(picture)
        return out

    right = run(pictures)
    lines = next(iter(decoder.pictures.values())).field(0x3C)

    def off(damaged):
        return [None if a is None else round(float(np.abs(a[2].astype(int) - b[2]).mean()), 2) for a, b in zip(damaged, right, strict=True)]

    cut = run([without_slice(one, 3) if n == 20 else one for n, one in enumerate(pictures)])
    lost = run([None if n == 20 else one for n, one in enumerate(pictures)])
    held = []
    for data in pictures[:16]:  # nobody gives a buffer back
        clock[0] += 1
        decoder.give(data, clock[0])
    time.sleep(1.0)
    while not decoder.got.empty():
        held.append(decoder.got.get()[1])
    count = len(held)
    decoder.take_back(held[0])
    decoder.got.get(timeout=3)
    print(
        json.dumps(
            {
                "took": sorted(one[0] for one in right[1:])[len(right) // 2],
                "stride": right[0][3],
                "lines": lines,
                "whole": all(one[1] for one in right),
                "cut_sizes": [one[1] for one in cut],
                "cut": off(cut),
                "lost_sizes": [one and one[1] for one in lost],
                "lost": off(lost),
                "held": count,
                "errors": decoder.errors,
            }
        ),
        flush=True,
    )
    decoder.stop()


def coded_lines():
    from apps import hal as h

    decoder = h.Decoder(h.load(), codec=1)
    # units of HEVC: a slice's type is below 32, and the first of a picture has its first bit set
    data = pathlib.Path(sys.argv[2]).read_bytes()
    firsts = [at for _, at, _ in units(data) if data[at + 3] >> 1 & 63 < 32 and data[at + 5] & 0x80]
    decoder.give(data[: firsts[1]], 1)
    _, picture = decoder.got.get(timeout=8)
    print(picture.field(0x3C), flush=True)
    decoder.stop()


# ---- the tests


def program(display, name, *words):
    env = {**os.environ, **display.env}
    return subprocess.Popen([sys.executable, "-m", "tests.test_display", name, *words], env=env, stdin=-1, stdout=-1, text=True)


def said(process):
    line = process.stdout.readline()
    if not line:
        raise SystemExit(f"FAIL {process.args[3]} ended")
    return json.loads(line)


def the_clock(root):
    display = Display(root / "clock")
    one, two = program(display, "syncs", "4"), program(display, "syncs", "6")
    a, b = np.array(said(one)), np.array(said(two))
    period = float(np.median(np.diff(a)))
    check("the panel's own clock: 9992 us, 0.08 % faster than a PC's 100 Hz", abs(period - 9992.09) < 15, f"{period:.0f} us")
    apart = np.abs(a[:, None] - b[None, :]).min(1)
    check("two programs see the same refreshes", float(np.median(apart)) < 1000, f"{np.median(apart):.0f} us apart")
    display.close()

    display = Display(root / "slow", hz=60)
    period = float(np.median(np.diff(said(program(display, "syncs", "4")))))
    check("another rate", abs(period - 16667) < 30, f"{period:.0f} us")
    display.close()


def the_latch(root):
    display = Display(root / "latch")
    out = said(program(display, "pushes"))
    fresh = {turn.pts: turn.sync_us for turn in display.turns() if turn.fresh}
    waits = {early: [(fresh[n] - at) / 1e3 for n, when, at in out if when == early and n in fresh] for early in (1500, 400)}
    middle = {early: float(np.median(one)) for early, one in waits.items()}
    check("a push 1.5 ms before the refresh is in it", abs(middle[1500] - 1.5) < 0.6, f"{middle[1500]:.1f} ms")
    check("one 0.4 ms before it waits for the next", abs(middle[400] - 10.4) < 0.6, f"{middle[400]:.1f} ms")
    count, drop, _, repeats, _ = display.counters()
    check("shown and repeated make up the refreshes", count + repeats == display.turned() and count + drop == 120, f"{count} + {repeats}")
    text = display.text("plane")
    check(
        "the counters are in the text as well",
        "frame cnt: " in text and "total repeat: " in text and text.index("VOP 1") > text.index("plane 6"),
    )
    check("the text names who has the plane", "plane 4 - video: order  0, used by pid" in display.text("status"))
    display.close()


def the_crop(root):
    display = Display(root / "crop")
    process = program(display, "crops")
    refused = said(process)["refused"]
    turns = display.turns()
    moved = [turn.cx for turn in turns if turn.cy == 60]
    steps = [b - a for a, b in itertools.pairwise(moved) if b != a]
    check(
        "the part that is shown moves at each refresh, without a new picture", steps.count(2) >= 55 and turns[-1].count == 1, turns[-1].cx
    )
    check("a part beyond the picture is refused", refused != 0)
    at_left = display.pixel(0, 500)[0]
    wanted = (16 + 219 * 118 / 2303 - 16) * 298 / 256
    check("and the panel shows that part", abs(at_left - wanted) < 4, f"{at_left}, not {wanted:.0f}")
    process.kill()
    display.close()


def the_eyes(root):
    display = Display(root / "eyes")
    process = program(display, "eyes")
    said(process)
    left, right = display.pixel(640, 700), display.pixel(640, 700, right=True)
    check("two eyes: each has its half", abs(left[0] - 51) < 4 and abs(right[0] - 191) < 4, f"{left[0]}, {right[0]}")
    row = [display.pixel(x, 0)[0] > 200 for x in range(0, 1280, 10)]
    second = [display.pixel(x, 1)[0] > 200 for x in range(0, 1280, 10)]
    check(
        "a menu with lines of 1920 comes out garbled, in the left eye only",
        row.count(True) == 4 and second[74:78] == [True] * 4 and display.pixel(120, 0, right=True)[0] < 200,
    )
    check("the timing says so", " 1901 " in display.text("timing").splitlines()[0])
    process.kill()
    process.wait()
    check("it stays when its program is killed", " 1901 " in display.text("timing").splitlines()[0])
    display.close()


def the_decoder(root):
    display = Display(root / "decoder")
    film = clip(root / "film.h264", count=60, slices=4, key=40)
    process = program(display, "decoding", str(film))
    out = said(process)
    check("a picture for each buffer, lines of 2048 bytes", out["whole"] and out["stride"] == 2048, out["stride"])
    check("it takes 3 ms or what this computer needs", 2900 < out["took"] < 9000, f"{out['took']} us")
    check("a slice missing: size 0 and no error", [n for n, size in enumerate(out["cut_sizes"]) if not size] == [20] and not out["errors"])
    check("then wrong pictures until the keyframe", min(out["cut"][21:40]) > 0.3 and max(out["cut"][40:]) < 0.01, out["cut"][19:42])
    check("a picture missing: no sign at all", all(size for n, size in enumerate(out["lost_sizes"]) if n != 20))
    check("and wrong pictures until the keyframe", min(out["lost"][21:40]) > 0.3 and max(out["lost"][40:]) < 0.01, out["lost"][21:24])
    tall = clip(root / "tall.hevc", count=8, codec="hevc", block=16)
    lines = said(program(display, "coded_lines", str(tall)))
    check(
        "HEVC in blocks of 16 comes with all 1088 lines, H.264 with 1080",
        lines == 1088 and out["lines"] == 1080,
        f"{lines}, {out['lines']}",
    )
    check("with all 12 output buffers out it waits for one", out["held"] == 12, out["held"])
    process.kill()
    display.close()


def main():
    root = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-display-"))
    try:
        for test in (the_clock, the_latch, the_crop, the_eyes, the_decoder):
            test(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("all good" if not wrong else "FAILED")
    return 1 if wrong else 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        {"pushes": pushes, "syncs": syncs, "crops": crops, "eyes": eyes, "decoding": decoding, "coded_lines": coded_lines}[sys.argv[1]]()
    else:
        raise SystemExit(main())
