# SPDX-License-Identifier: AGPL-3.0-or-later
"""The camera draws while somebody looks, only then, and a stored pose gives the same picture again."""

import contextlib
import io
import json
import math
import pathlib
import struct
import subprocess
import tempfile
import threading
import time
from typing import Any

import numpy as np
from PIL import Image

from chain import panel
from chain.paths import BIN


def poses(pipe, seconds):
    """A slow turn 12 m up."""
    end = time.monotonic() + seconds
    with contextlib.suppress(BrokenPipeError, ValueError):  # the camera was ended
        while time.monotonic() < end:
            t = time.monotonic() + 0.05
            pipe.write(struct.pack("<10d", t, 30, 0, 12, math.cos(t / 8), 0, 0, math.sin(t / 8), 25, 40))
            pipe.flush()
            time.sleep(0.005)


def main():
    folder = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-camera-"))
    camera: Any = subprocess.Popen([BIN / "camera", folder / "video", "1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    threading.Thread(target=poses, args=(camera.stdin, 5), daemon=True).start()
    taken = {}
    threading.Thread(target=lambda: taken.update((int(line.split()[0]), line.split()[1:]) for line in camera.stdout), daemon=True).start()
    time.sleep(1.5)
    video = panel.video(folder)
    assert video, "no picture memory"
    drawn = sum(panel.SLOT.unpack_from(video, panel.HEAD.size + n * panel.SLOT_SIZE)[1] > 0 for n in range(panel.SLOTS))
    print("ok  " if not drawn else "FAIL", f"nobody looks: {drawn} pictures drawn")
    began, seen = time.monotonic(), {}
    for message in panel.pictures(folder):
        size = int.from_bytes(message[:4], "little")
        seen[json.loads(message[4 : 4 + size])["n"]] = message[4 + size :]
        if time.monotonic() - began > 2:
            break
    print("ok  " if len(seen) >= 20 else "FAIL", f"somebody looks: {len(seen)} pictures in 2 s")
    camera.kill()
    with contextlib.suppress(BrokenPipeError):
        camera.stdin.close()
    number = max(n for n in seen if n in taken)
    near = [taken[n] for n in range(number - 3, number + 4) if n in taken]
    pose = taken[number]
    line = f"{pose[8].decode()} {pose[9].decode()} {len(near)} " + " ".join(
        f"{(int(p[0]) - int(pose[0])) / 1e6:.6f} " + " ".join(v.decode() for v in p[1:8]) for p in near
    )
    again = subprocess.run([BIN / "camera", "again"], input=line.encode() + b"\n", capture_output=True, check=True).stdout[4:]
    a, b = (np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"), float) for jpeg in (seen[number], again))
    apart = float(np.abs(a - b).mean())
    print("ok  " if apart < 4 else "FAIL", f"the same picture from its stored pose: {apart:.1f} of 255 apart")
    return drawn > 0 or len(seen) < 20 or apart >= 4


raise SystemExit(main())
