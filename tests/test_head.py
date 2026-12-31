# SPDX-License-Identifier: AGPL-3.0-or-later
"""The head that both stand-ins of the MCU send: 100 attitudes a second for good, each with the stamp and the angles of its moment."""

import itertools
import math
import pathlib
import shutil
import subprocess
import tempfile

from chain.paths import ROOT
from goggles import head

FAST = "0 0 0 0\n1 0 0 0  # still\n1.3 60 0 0  # 200 degrees a second\n2 60 -20 5\n"


def between(poses, t):
    """The angles of a track at t, the slow and plain way."""
    for a, b in itertools.pairwise(poses):
        if a[0] <= t <= b[0]:
            part = (t - a[0]) / (b[0] - a[0])
            return [x + (y - x) * part for x, y in zip(a[1:], b[1:], strict=True)]
    return poses[-1][1:]


def turned(angles):
    """Yaw, then pitch, then roll, as a quaternion."""

    def times(a, b):
        (w, x, y, z), (p, q, r, s) = a, b
        return (w * p - x * q - y * r - z * s, w * q + x * p + y * s - z * r, w * r - x * s + y * p + z * q, w * s + x * r - y * q + z * p)

    yaw, pitch, roll = (math.radians(a) / 2 for a in angles)
    around_z, around_y = (math.cos(yaw), 0, 0, math.sin(yaw)), (math.cos(pitch), 0, math.sin(pitch), 0)
    return times(times(around_z, around_y), (math.cos(roll), math.sin(roll), 0, 0))


def degrees_apart(a, b):
    return math.degrees(2 * math.acos(min(1, abs(sum(x * y for x, y in zip(a, b, strict=True))))))


def main():
    with tempfile.TemporaryDirectory(prefix="tgemu-head-") as folder:
        file, program = pathlib.Path(folder) / "head", pathlib.Path(folder) / "head_test"
        cc = shutil.which("cc") or "cc"
        subprocess.run([cc, "-D_GNU_SOURCE", "-O2", "-Wall", "-Wextra", "-o", program, ROOT / "tests/head_test.c", "-lm"], check=True)

        def sent(packets, *more):
            said = subprocess.run([program, file, str(packets), *map(str, more)], check=True, capture_output=True, text=True).stdout
            return [[float(word) for word in line.split()] for line in said.splitlines()]

        one = head.Head(file)
        poses = head.track(FAST)
        one.turn(poses)
        got = sent(300)
        assert [b[2] - a[2] for a, b in itertools.pairwise(got)] == [10000] * 299, "a stamp is not 10 ms after the one before"
        drift = (got[-1][0] - got[0][0]) - 299 * 10000
        assert abs(drift) < 5000, f"{drift} us beside the clock after 3 s"
        assert {row[3] for row in got} == {100}
        for row in got:
            off = degrees_apart(row[4:], turned(between(poses, row[1] / 1e6)))
            assert off < 0.1, f"{off} degrees beside the track at {row[1] / 1e6} s"

        one.ask({"track": head.swing(15, 0.5, "pitch"), "repeats": True})
        pitch = [math.degrees(2 * math.asin(row[6])) for row in sent(200)]
        assert abs(max(pitch) - 15) < 0.1 and abs(min(pitch) + 15) < 0.1, (min(pitch), max(pitch))
        assert sum(a < 0 <= b for a, b in itertools.pairwise(pitch)) in (3, 4, 5), "two swings a second"

        late = sent(40, 20)
        steps = [b[2] - a[2] for a, b in itertools.pairwise(late)]
        assert max(steps) >= 490000 and steps.count(10000) == 38, f"what is long over must be lost, not sent at once: {steps}"

        one.ask([10, 0, 0])
        assert degrees_apart(sent(1)[0][4:], turned([10, 0, 0])) < 0.05
        for wrong in ([[0, 0, 0, 0], [0, 1, 0, 0]], [[1, 0, 0, 0]], []):
            try:
                one.turn(wrong)
            except ValueError:
                continue
            raise AssertionError(f"taken as a track: {wrong}")
    print("all good")


if __name__ == "__main__":
    main()
