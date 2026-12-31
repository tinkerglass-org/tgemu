# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the head turns: angles over time, in the memory that the stand-ins of the MCU read (goggles/ui/head.h). A track is a list of
[seconds, yaw, pitch, roll]; a head that is still has one pose. Standard library only: the rig runs it on the system's Python."""

import itertools
import math
import mmap
import pathlib
import re
import struct
import time

RIG_H = dict(re.findall(r"^#define (RIG_\w+) +(\S+)$", (pathlib.Path(__file__).parent / "ui/rig.h").read_text(), re.M))
MOST = int(RIG_H["RIG_POSES"])
TOP, POSE = struct.Struct("<IIqqI4x"), struct.Struct("<ffff")  # rig_head, rig_pose
AXES = ("yaw", "pitch", "roll")


def swing(degrees, seconds, axis="yaw"):
    """To both sides and back in `seconds`, as a sine; the track of one period."""
    if axis not in AXES or not 0.05 <= seconds <= MOST / 100:
        raise ValueError(f"swing DEGREES SECONDS [{'|'.join(AXES)}], in 0.05 to {MOST // 100} seconds")
    steps = max(100, math.ceil(seconds * 100))  # straight from one to the next: less than 0.001 of the swing beside the sine
    at = AXES.index(axis)
    return [
        [n / steps * seconds, *(degrees * math.sin(2 * math.pi * n / steps) if i == at else 0 for i in range(3))] for n in range(steps + 1)
    ]


def track(text):
    """From a file: a line for each pose, `seconds yaw pitch roll` in degrees, # begins a comment."""
    poses = []
    for number, line in enumerate(text.splitlines(), 1):
        words = line.partition("#")[0].split()
        try:
            if words:
                s, yaw, pitch, roll = map(float, words)
                poses.append([s, yaw, pitch, roll])
        except ValueError:
            raise ValueError(f"line {number} is not `seconds yaw pitch roll`: {line[:60]}") from None
    return poses


class Head:
    """The MCU's side. Made when the power comes on: its clock begins."""

    def __init__(self, path):
        with open(path, "w+b") as f:
            f.truncate(TOP.size + POSE.size * MOST)
            self.memory = mmap.mmap(f.fileno(), 0)
        self.seq, self.clock = 0, time.monotonic_ns() // 1000
        self.turn([[0, 0, 0, 0]])

    def turn(self, poses, repeats=False):
        """From now on. The last pose stays, or it begins again."""
        if not 0 < len(poses) <= MOST or any(b[0] <= a[0] for a, b in itertools.pairwise(poses)) or poses[0][0] != 0:
            raise ValueError(f"a track has 1 to {MOST} poses, the first at 0 s, each later than the one before")
        self.write(self.seq + 1, len(poses), repeats)
        self.memory[TOP.size : TOP.size + POSE.size * len(poses)] = b"".join(POSE.pack(*pose) for pose in poses)
        self.write(self.seq + 2, len(poses), repeats)
        self.seq += 2

    def write(self, seq, count, repeats):
        TOP.pack_into(self.memory, 0, seq, count, self.clock, time.monotonic_ns() // 1000, repeats)

    def ask(self, what):
        """[yaw, pitch, roll], or {"track": [[seconds, yaw, pitch, roll], ...], "repeats": bool}."""
        if isinstance(what, dict):
            self.turn(what["track"], bool(what.get("repeats")))
        else:
            self.turn([[0, *what]])
