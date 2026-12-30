# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the pilot sees with the Analog mod: pictures from analog/native/live.h's `seen_picture`, for the page."""

import mmap
import struct
import time

from chain import panel

HEAD = struct.Struct("<II6f")
SIZE = HEAD.size + 400000


def pictures(folder):
    seen, done, video = None, 0, None
    while True:
        time.sleep(0.008)
        video = video or panel.video(folder)
        if video:
            struct.pack_into("<q", video, 8, time.monotonic_ns() // 1000)  # somebody looks
        if not seen:
            try:
                with open(folder / "seen", "rb") as f:
                    seen = mmap.mmap(f.fileno(), SIZE, access=mmap.ACCESS_READ)
            except (OSError, ValueError):
                time.sleep(0.5)
                yield panel.message({"none": True})
                continue
        number, size, metres, wall, null, cn, dbm, gain = HEAD.unpack_from(seen, 0)
        if number == done or number % 2 or not size:
            continue
        jpeg = seen[HEAD.size : HEAD.size + size]
        if HEAD.unpack_from(seen, 0)[0] != number:
            continue
        done = number
        signal = {"cn": round(cn, 1), "metres": round(metres), "wall": round(wall), "null": round(null), "dbm": round(dbm), "gain": gain}
        yield panel.message({"n": number, "signal": signal}, jpeg)
