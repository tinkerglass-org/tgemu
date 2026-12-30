# SPDX-License-Identifier: AGPL-3.0-or-later
"""A flight of ./tgemu run behind DJI's UI: its pictures under the live view, and the telemetry that came over Wi-Fi.

It can be in the air, or a stored one, whose pictures are drawn again.
"""

import contextlib
import json
import math
import os
import struct
import subprocess
import sys
import threading
import time

from chain import child, crsf, field, panel, stored
from chain.paths import RUNS
from chain.run import answers
from dji.build import HERE

PORT = 14550
TELEMETRY = struct.Struct("<4d5f3i")  # dji/shim/telemetry.c: lat lon home_lat home_lon yaw alt speed course home_alt armed home_valid sats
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


def home_of(folder):
    """The flight's home point from its first truth line, else the made-up field's home."""
    with open(folder / "log.jsonl") as log:
        for line in log:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("ev") == "truth" and e.get("home"):
                return float(e["home"][0]), float(e["home"][1])
            if e.get("t", 0.0) > 2.0:
                break
    return float(field.HOME[0]), float(field.HOME[1])


class Feed:
    def __init__(self, folder, sandbox):
        self.folder, self.sandbox, self.ended = folder, sandbox, threading.Event()
        self.flying = answers(folder / "ctl.sock")
        self.began = time.monotonic()  # of a stored flight here
        self.programs = []
        home = home_of(folder)
        self.state = {
            "lat": 0.0,
            "lon": 0.0,
            "home_lat": home[0],
            "home_lon": home[1],
            "yaw": 0.0,
            "alt": 0.0,
            "speed": 0.0,
            "course": 0.0,
            "home_alt": 0.0,
            "armed": 0,
            "home_valid": 0,
            "sats": 0,
        }
        self.wrote = 0.0

    def telemetry(self, data):
        """Updates the OSD state from one CRSF frame and writes it for dji/shim/telemetry.c."""
        raw = bytes.fromhex(data)
        if not crsf.is_frame(raw):
            return
        kind = raw[2]
        if kind == crsf.GPS:
            one = crsf.position(raw)
            if one["lat"] != 0.0 or one["lon"] != 0.0:
                self.state |= {k: one[k] for k in ("lat", "lon", "alt", "speed", "course", "sats")}
                if one["sats"] >= 4:  # the flight controller keeps its home when satellites are lost later
                    if not self.state["home_valid"]:
                        self.state["home_alt"] = one["alt"]
                    self.state["home_valid"] = 1
        elif kind == crsf.ATTITUDE:
            _, _, yaw = crsf.attitude(raw)
            self.state["yaw"] = math.degrees(yaw)
        elif kind == crsf.MODE:
            mode = crsf.text(raw)
            self.state["armed"] = int(mode == "!FS!" or not mode.endswith(("*", "!", "?")))
        else:
            return
        now = time.monotonic()
        if now - self.wrote < 0.04:
            return
        self.wrote = now
        s = self.state
        target = self.sandbox.tmp / "telemetry"
        part = self.sandbox.tmp / "telemetry.tmp"
        part.write_bytes(
            TELEMETRY.pack(
                s["lat"],
                s["lon"],
                s["home_lat"],
                s["home_lon"],
                s["yaw"],
                s["alt"],
                s["speed"],
                s["course"],
                s["home_alt"],
                s["armed"],
                s["home_valid"],
                s["sats"],
            )
        )
        os.replace(part, target)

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
                    self.telemetry(one[1])
                    yield one[1].encode() + b"\n"

    def end(self):
        self.ended.set()
        for program in self.programs:
            program.kill()
            program.wait()
            with contextlib.suppress(BrokenPipeError):
                program.stdin.close()
        with contextlib.suppress(OSError):
            (self.sandbox.tmp / "telemetry").unlink()
