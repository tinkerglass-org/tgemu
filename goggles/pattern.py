# SPDX-License-Identifier: AGPL-3.0-or-later
"""The smallest UI behind the page, to prove that nothing there knows ours: a moving bar, and the keys that came, as blocks. pattern.py
FOLDER
"""

import json
import mmap
import os
import pathlib
import struct
import sys
import threading
import time

W, H, HEAD = 640, 360, 64
KEYS = ("UP", "DOWN", "LEFT", "RIGHT", "OK", "BACK")


def main():
    folder = pathlib.Path(sys.argv[1])
    dev = pathlib.Path(f"/dev/shm/tgemu-pattern-{os.getpid()}-0")
    dev.mkdir()
    os.mkfifo(dev / "keys")
    down = set()

    def listen():
        with os.fdopen(os.open(dev / "keys", os.O_RDWR)) as lines:
            for line in lines:
                name, _, on = line.strip().partition(" ")
                (down.add if on == "1" else down.discard)(name)

    with open(dev / "frame", "w+b") as f:
        f.truncate(HEAD + W * H * 4)
        m = mmap.mmap(f.fileno(), 0)
    m[:HEAD] = struct.pack("<4sIIIII40x", b"TGFR", 0, W, H, W * 4, 0)
    threading.Thread(target=listen, daemon=True).start()
    ended = threading.Event()
    threading.Thread(target=lambda: (sys.stdin.read(), ended.set()), daemon=True).start()
    (folder / "goggles.json").write_text(
        json.dumps({"ui": "pattern", "frame": str(dev / "frame"), "keys": str(dev / "keys"), "net": os.getpid(), "can": []})
    )
    seq = 0
    while not ended.is_set():
        line = bytearray(b"\x30\x28\x20\xff" * W)
        at = seq * 2 % (W - 20) * 4
        line[at : at + 80] = b"\xf5\xc8\x5a\xff" * 20
        for n, name in enumerate(KEYS):
            if name in down:
                line[n * 400 : n * 400 + 200] = b"\xff" * 200
        m[4:8] = struct.pack("<I", seq + 1)
        m[HEAD:] = bytes(line) * H
        seq += 2
        m[4:8] = struct.pack("<I", seq)
        time.sleep(0.03)
    for name in ("keys", "frame"):
        (dev / name).unlink()
    dev.rmdir()


main()
