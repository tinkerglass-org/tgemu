# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles' display and decoder for a mod's program that runs as a plain program of this PC: goggles/ui/hal.c and vcodec.c, with a
folder of their own, and what they show.
"""

import mmap
import pathlib
import struct
import subprocess
import time

from apps.clips import BITS, CHECK, COLOURS, LOOK_Y, number_in
from chain.paths import BIN, BUILD

# goggles/ui/rig.h
PLANE, COUNT, TURN = 144, struct.Struct("<4Ii12x"), struct.Struct("<2Q4I32s")
EYES, PLANES, VIDEO, TURNS = 2, 8, 4, 4096
COUNTS_AT = EYES * PLANES * PLANE
TIMING_AT = COUNTS_AT + EYES * PLANES * COUNT.size
TURNS_AT = TIMING_AT + 8
SIZE = TURNS_AT + TURNS * TURN.size
FRAME_HEAD, W, H = 64, 1920, 1080

LINE_US, FIRST_LINE_US = 8.99, 140  # from a refresh to the light of its first line, and from one line to the next (from the panel's timing)


def lit_us(sync_us, line=H // 2):
    """When a line of the picture lights up."""
    return sync_us + FIRST_LINE_US + line * LINE_US


class Turn:
    """What the video plane showed in one refresh."""

    def __init__(self, raw):
        self.sync_us, self.pts, self.count, fresh, self.cx, self.cy, levels = TURN.unpack(raw)
        self.fresh = bool(fresh)
        self.number = number_in(levels[: 2 + BITS + CHECK])  # of the clip's picture; None: none of ours, a black one for example


class Display:
    """settings: hz, latch_us, late=(percent, us), decode_us (docs/display.md)."""

    def __init__(self, folder, **settings):
        self.folder = pathlib.Path(folder)
        self.folder.mkdir(parents=True)
        words = [f"{name}={','.join(map(str, value)) if isinstance(value, tuple) else value}" for name, value in settings.items()]
        (self.folder / "settings").write_text(" ".join(words) + "\n")
        (self.folder / "panel").write_bytes(bytes(SIZE))
        self.env = {"TGEMU_DISPLAY": str(self.folder), "LD_LIBRARY_PATH": str(BUILD / "native/system/lib64")}
        self.frame = self.folder / "frame"
        self.panel = subprocess.Popen([BIN / "panel", self.folder, self.frame])
        with open(self.folder / "panel", "rb") as f:
            self.map = mmap.mmap(f.fileno(), SIZE, prot=mmap.PROT_READ)

    def close(self):
        self.panel.kill()
        self.panel.wait()
        self.map.close()

    def turned(self):
        """Refreshes of the video plane so far."""
        return struct.unpack_from("<I", self.map, TIMING_AT + 4)[0]

    def turns(self, since=0):
        """Those from number `since` on. 40 s of them are kept."""
        end = self.turned()
        since = max(since, end - TURNS + 8)
        return [Turn(self.map[at : at + TURN.size]) for n in range(since, end) for at in [TURNS_AT + n % TURNS * TURN.size]]

    def counters(self, eye=0, plane=VIDEO):
        """count, drop, repeat, total repeat and pid, as in the file "plane"."""
        return COUNT.unpack_from(self.map, COUNTS_AT + (eye * PLANES + plane) * COUNT.size)

    def text(self, name):
        path = self.folder / name
        return path.read_text() if path.exists() else ""

    def pixel(self, x, y, right=False):
        """(red, green, blue) of the picture as the panel shows it, all planes together."""
        with open(f"{self.frame}{'.right' if right else ''}", "rb") as f:
            f.seek(FRAME_HEAD + (y * W + x) * 4)
            blue, green, red, _ = f.read(4)
        return red, green, blue

    def colours_wrong(self, tolerance=6):
        """The clip's three known colours, where the panel shows others: {name: (wanted, seen)}."""
        out = {}
        for n, (name, wanted) in enumerate(COLOURS.items()):
            seen = self.pixel(n * W // 3 + W // 6, LOOK_Y)
            if max(abs(a - b) for a, b in zip(wanted, seen, strict=True)) > tolerance:
                out[name] = (wanted, seen)
        return out

    def until(self, there, seconds=5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if there():
                return True
            time.sleep(0.01)
        return False
