# SPDX-License-Identifier: AGPL-3.0-or-later
"""The drone's camera and DJI's video link: pictures of a made-up world from where the flight really is (camera/camera.c).

Settings: camera_angle, degrees it looks up from the frame, video_delay, ms from the middle row's light to the decoder's output
(DJI publishes none for the way through goggles; 40 is a guess), camera_full, draw also while nobody looks.
"""

import asyncio
import math
import os
import struct
import subprocess

from chain import child
from chain.field import HOME, metres
from chain.part import Part, udp
from chain.paths import BIN

part = Part()


def states(pipe):
    """Passes each fdm_packet on as what camera/camera.c reads."""

    def took(data):
        f = struct.unpack("<18d", data[:144])
        east, north = metres(f[15], f[14])
        state = (
            f[0] + part.set["start"],
            east,
            north,
            f[16] - HOME[2] + 0.15,
            *f[7:11],
            part.set.get("camera_angle", 25),
            part.set.get("video_delay", 40),
        )
        if all(map(math.isfinite, state)):
            pipe.write(struct.pack("<10d", *state))
            pipe.flush()

    return took


async def main():
    threads = str(min(8, max(2, (os.cpu_count() or 4) // 2)))
    full = "1" if part.set.get("camera_full") else "0"
    camera = child.start(
        [BIN / "camera", f"{part.folder}/video", str(part.set.get("seed", 1)), full],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "OMP_NUM_THREADS": threads, "OMP_WAIT_POLICY": "passive"},
    )
    await udp(states(camera.stdin), part.ports["sight"])
    reader = asyncio.StreamReader()
    await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), camera.stdout)
    poses = []
    async for line in reader:  # where each picture was taken: enough to draw it again
        poses.append([float(v) if b"." in v else int(v) for v in line.split()])
        if len(poses) == 10:
            part.say(ev="cam", poses=poses)
            poses = []
    camera.wait()
    raise SystemExit(f"the camera ended: {camera.returncode}")


if __name__ == "__main__":
    part.run(main)
