# SPDX-License-Identifier: AGPL-3.0-or-later
"""A flight of ./tgemu run behind DJI's UI: its pictures under the live view, and the telemetry that came over Wi-Fi.

It can be in the air, or a stored one, whose pictures are drawn again.
"""

import contextlib
import json
import struct
import subprocess
import sys
import threading
import time

from chain import child, panel, stored
from chain.paths import RUNS
from chain.run import answers
from dji.build import HERE

PORT = 14550
SEND = f"""
import fcntl, socket, struct, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
fcntl.ioctl(s, 0x8914, struct.pack("16sh14x", b"lo", 1))  # SIOCSIFFLAGS: up
for line in sys.stdin:
    s.sendto(bytes.fromhex(line), ("127.0.0.1", {PORT}))
"""


def flight(name):
    """Its folder. auto: the newest one that is in the air, or None."""
    if name == "none":
        return None
    if name != "auto":
        if not (RUNS / name / "log.jsonl").exists():
            raise SystemExit(f"no run {name} in {RUNS}")
        return RUNS / name
    return next((c.parent for c in sorted(RUNS.glob("2*/ctl.sock"), reverse=True) if answers(c) and (c.parent / "video").exists()), None)


def told(line):
    """(when, frame) of a line of the log, if it is telemetry that reached the goggles."""
    try:
        e = json.loads(line)
    except ValueError:
        return None
    return (e.get("t", 0.0), e["data"]) if e.get("hop") == "wifi" and e.get("way") == "down" and e.get("data") else None


class Feed:
    def __init__(self, folder, sandbox):
        self.folder, self.sandbox, self.ended = folder, sandbox, threading.Event()
        self.flying = answers(folder / "ctl.sock")
        self.began = time.monotonic()  # of a stored flight here
        self.programs = []

    def start(self):
        self.run(self.live if self.flying else self.again, [HERE / "video", self.sandbox.tmp / "video.bgra"])
        into = ["nsenter", "-t", str(self.sandbox.inside()), "-U", "--preserve-credentials", "-n", "--"]
        self.run(self.frames, [*into, sys.executable, "-c", SEND])

    def run(self, what, program):
        process = child.start(["nice", "-n", "19", *program], stdin=subprocess.PIPE)
        self.programs.append(process)

        def work():
            try:
                for data in what():
                    process.stdin.write(data)
                    process.stdin.flush()
            except (BrokenPipeError, ValueError):  # it was ended
                pass

        threading.Thread(target=work, daemon=True).start()

    def live(self):
        """Each new JPEG that the camera of the flight makes, at most 25 a second."""
        video, last = panel.video(self.folder), 0
        while not self.ended.wait(0.04):
            struct.pack_into("<q", video, 8, time.monotonic_ns() // 1000)  # panel.HEAD: somebody looks, so go on drawing
            newest = panel.HEAD.unpack_from(video)[1]
            for number in range(newest, max(last, newest - 16), -1):
                at = panel.HEAD.size + number % panel.SLOTS * panel.SLOT_SIZE
                seen, size = panel.SLOT.unpack_from(video, at)[:2]
                if seen != number or not 0 < size <= panel.JPEG:
                    continue
                at_jpeg = at + panel.SLOT.size
                jpeg = video[at_jpeg : at_jpeg + size]
                if panel.SLOT.unpack_from(video, at)[0] == number:
                    last = number
                    yield size.to_bytes(4, "little") + jpeg
                    break

    def again(self):
        """The pictures of a stored flight, at the time that its log gives them."""
        when = []
        with open(self.folder / "log.jsonl") as log:
            for e in map(json.loads, log):
                if e.get("ev") == "cam" and e.get("poses"):
                    newest = max(pose[1] for pose in e["poses"])
                    when += [(e["t"] + (pose[1] - newest) / 1e6, pose[0]) for pose in e["poses"]]
        when.sort()
        done = None
        while when and not self.ended.wait(0.04):
            now = time.monotonic() - self.began
            number = next((n for t, n in reversed(when) if t <= now), when[0][1])
            if number != done:
                jpeg = stored.again.draw(self.folder.name, number)
                yield len(jpeg).to_bytes(4, "little") + jpeg
                done = number

    def frames(self):
        """The telemetry, as lines of hex. That of a flight in the air so far goes at once."""
        with open(self.folder / "log.jsonl") as log:
            rest = ""
            while not self.ended.is_set():
                line = rest + log.readline()
                if not line.endswith("\n"):
                    rest = line
                    if not self.flying:
                        return
                    self.ended.wait(0.03)
                    continue
                rest = ""
                if one := told(line):
                    if not self.flying:
                        self.ended.wait(max(0, self.began + one[0] - time.monotonic()))
                    yield one[1].encode() + b"\n"

    def end(self):
        self.ended.set()
        for program in self.programs:
            program.kill()
            program.wait()
            with contextlib.suppress(BrokenPipeError):
                program.stdin.close()
