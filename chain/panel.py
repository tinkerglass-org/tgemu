# SPDX-License-Identifier: AGPL-3.0-or-later
"""The camera's pictures, for the page. Reads the memory of camera/video.h in the run's folder; the offsets here are its own."""

import json
import mmap
import struct
import time

SLOTS, JPEG = 24, 262144
HEAD = struct.Struct("<IIqII")
SLOT = struct.Struct("<IIqqff4f3f")
SLOT_SIZE = (SLOT.size + JPEG + 7) // 8 * 8
SIZE = HEAD.size + SLOTS * SLOT_SIZE


def video(folder):
    try:
        with open(folder / "video", "r+b") as f:
            return mmap.mmap(f.fileno(), SIZE)
    except (OSError, ValueError):
        return None


def message(head, *blobs):
    """Length of the JSON, the JSON with the lengths of what follows, and that."""
    text = json.dumps({**head, "sizes": [len(b) for b in blobs]}, separators=(",", ":")).encode()
    return struct.pack("<I", len(text)) + text + b"".join(blobs)


def pictures(folder):
    """Every second picture the camera makes."""
    done, v = 0, None
    while True:
        time.sleep(0.008)
        v = v or video(folder)
        if not v:
            time.sleep(0.5)
            yield message({"none": True})
            continue
        struct.pack_into("<q", v, 8, time.monotonic_ns() // 1000)  # somebody looks: the camera draws
        newest = HEAD.unpack_from(v)[1]
        for number in range(newest - newest % 2, max(done, newest - 6), -2):
            at = HEAD.size + number % SLOTS * SLOT_SIZE
            seen, size = SLOT.unpack_from(v, at)[:2]
            jpeg = v[at + SLOT.size : at + SLOT.size + size]
            if seen == number and size and SLOT.unpack_from(v, at)[0] == number:
                done = number
                yield message({"n": number}, jpeg)
                break
