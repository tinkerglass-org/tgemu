# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles' screen as DJI's media server gives it to a phone: H.264 with its headers apart, into the file of goggles/ui/liveview.h.
python -m goggles.liveview FRAME LIVEVIEW [FPS]
"""

import mmap
import re
import struct
import subprocess
import sys
import threading
import time
from typing import Any

SLOTS, UNIT, HEAD = 32, 1 << 20, struct.Struct("<IIII")
SLOT = HEAD.size + UNIT
START = b"\0\0\0\1"


def units(stream):
    """The access units: each starts with a delimiter (type 9)."""
    rest = b""
    while data := stream.read1(1 << 16):
        *whole, rest = (rest + data).split(START + b"\x09")
        for unit in whole:
            if unit:
                yield START + b"\x09" + unit


def store(out, stream):
    number = 0
    for unit in units(stream):
        parts = [part for part in re.split(rb"\0\0\0?\x01", unit) if part]
        kinds = [part[0] & 31 for part in parts]
        extra = b"".join(START + part for part, kind in zip(parts, kinds, strict=True) if kind in (7, 8))
        body = b"".join(START + part for part, kind in zip(parts, kinds, strict=True) if kind in (1, 5))
        if not body or len(body) + len(extra) > UNIT:
            continue
        number += 1
        at = HEAD.size + number % SLOTS * SLOT
        out[at : at + 4] = bytes(4)
        out[at + HEAD.size : at + HEAD.size + len(body) + len(extra)] = body + extra
        out[at : at + HEAD.size] = HEAD.pack(number, len(body), len(extra), 5 in kinds)
        out[:4] = struct.pack("<I", number)


def main():
    frame, path, fps = sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 30
    with open(path, "w+b") as f:
        f.truncate(HEAD.size + SLOTS * SLOT)
        out = mmap.mmap(f.fileno(), 0)
    with open(frame, "rb") as f:
        screen = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)
    _, _, w, h, stride, _ = struct.unpack_from("<6I", screen)
    how = f"-f rawvideo -pix_fmt bgra -s {stride // 4}x{h} -r {fps} -i - -vf crop={w}:{h} -pix_fmt yuv420p -c:v libx264 -preset ultrafast"
    how += " -tune zerolatency -profile:v high -threads 3 -b:v 8M -maxrate 12M -bufsize 4M -g 30 -x264-params repeat-headers=1:aud=1"
    ffmpeg: Any = subprocess.Popen(
        ["ffmpeg", "-v", "error", *how.split(), "-f", "h264", "-"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    threading.Thread(target=store, args=(out, ffmpeg.stdout), daemon=True).start()
    due = time.monotonic()
    while ffmpeg.poll() is None:
        ffmpeg.stdin.write(memoryview(screen)[64 : 64 + stride * h])
        due = max(due + 1 / fps, time.monotonic() - 0.1)
        time.sleep(max(0, due - time.monotonic()))


main()
