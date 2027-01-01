# SPDX-License-Identifier: AGPL-3.0-or-later
"""Goggles as the page, the keys and `tg` know them, whichever UI is in them: ours (machine.py) or DJI's own.

All of it comes from FOLDER/goggles.json, which whoever starts the goggles writes (docs/goggles.md).
"""

import json
import os
import pathlib
import re
import shutil
import socket
import struct
import tempfile
import threading
import time

from chain import child
from chain.paths import BIN, ROOT, RUNS

DATA, VENDOR = "/data/tinkerglass", "/vendor/tinkerglass"
HOLD = 0.15  # s that a finger stays on a button; made up, a program that opens on the press is up before it is let go
SHM = pathlib.Path("/dev/shm")
HEAD = struct.Struct("<IIIIq")  # goggles/ui/panel.c, struct out
HUB, IMU, HUB_MAGIC = struct.Struct("<IHBBiI"), struct.Struct("<ffffIIQ"), 0x42484754  # TinkerGlass's device/sdk/tg_hub.h


class Failed(RuntimeError):
    pass


def memory(kind):
    """A folder of this process in memory: tgemu-KIND-PID-... Those of processes that were killed go first."""
    for old in SHM.glob("tgemu-*-*"):
        pid = old.name.split("-")[2]
        if pid.isdigit() and not pathlib.Path(f"/proc/{pid}").exists():
            shutil.rmtree(old, ignore_errors=True)
    return pathlib.Path(tempfile.mkdtemp(prefix=f"tgemu-{kind}-{os.getpid()}-", dir=SHM))


class Seen:
    def __init__(self, folder):
        self.folder = pathlib.Path(folder)
        self.config = json.loads((self.folder / "goggles.json").read_text())
        self.ui, self.can = self.config["ui"], self.config.get("can", [])
        self.root = pathlib.Path(self.config["root"]) if self.config.get("root") else None
        self.eye, self.looking = None, threading.Lock()

    def on(self):
        """Is the power on? Goggles without a switch are on while they are there."""
        return "power" not in self.can or (self.folder / "pid").exists()

    # ---- files ----

    def path(self, inside):
        """A file of the goggles as seen from here, also with the power off."""
        return pathlib.Path(f"{self.root}{inside}")

    def read(self, inside):
        try:
            return self.path(inside).read_text(errors="replace")
        except OSError:
            return ""

    def log(self):
        return self.read(f"{DATA}/log/tinkerglass.log.1") + self.read(f"{DATA}/log/tinkerglass.log")

    def session(self):
        """What tgd says of the session it runs: {} without one, only its pid while it gets ready. Its file outlives a power cut and the
        next start for a moment; the lock beside it does not. To try the lock would hold it, and a tgd that starts just then gives up."""
        try:
            lock = os.stat(self.path(f"{DATA}/run/session.lock"))
            where = f"{os.major(lock.st_dev):02x}:{os.minor(lock.st_dev):02x}:{lock.st_ino}"
            held = re.search(rf"FLOCK +ADVISORY +WRITE (\d+) {where} ", pathlib.Path("/proc/locks").read_text())
            if not held:
                return {}
            pid = re.search(r"^NSpid:.*\t(\d+)$", pathlib.Path(f"/proc/{held[1]}/status").read_text(), re.M)
        except FileNotFoundError:
            return self.says() if self.ui == "vm" else {}  # the files of a VM (vm/mods.py) have no lock, and no session's without a session
        except OSError:
            return {}
        said = self.says()
        return said if pid and said.get("tgd") == pid[1] else {"tgd": pid[1] if pid else held[1]}

    def says(self):
        return dict(re.findall(r"(\w+)=(\S+)", self.read(f"{DATA}/run/session")))

    def healthy(self):
        return self.session().get("healthy") == "1"

    def running(self):
        """The loader says that every module is there and the UI draws: what `tg` calls running."""
        health = dict(re.findall(r"(\w+)=(-?\d+)", self.read(f"{DATA}/run/health")))
        return (
            bool(health)
            and health["loaded"] == health["expected"]
            and int(health["frames"]) > 0
            and health["pid"] == self.session().get("ui")
        )

    @staticmethod
    def until(true, seconds, what):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if got := true():
                return got
            time.sleep(0.05)
        raise Failed(f"waited {seconds} s for {what}")

    # ---- hands and eyes ----

    def key(self, name, down=None):
        """Into the pipe. Never waits: without a reader (the power is off) the key is lost, as on the goggles."""
        try:
            pipe = os.open(self.config["keys"], os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return
        try:
            os.write(pipe, f"{name}\n".encode() if down is None else f"{name} {int(down)}\n".encode())
        finally:
            os.close(pipe)

    def press(self, *keys, hold=HOLD, gap=0.15):
        for name in keys:
            self.key(name, True)
            time.sleep(hold)
            self.key(name, False)
            time.sleep(gap)

    def ask(self, **line):
        """What is done to them besides the buttons (goggles/control.py): turn the head, connect a drone, take them off."""
        if not self.config.get("control"):
            raise Failed(f"{self.ui}: these goggles have buttons only")
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(3)
            s.connect(self.config["control"])
            s.sendall(json.dumps(line).encode() + b"\n")
            if (said := s.recv(1000).decode().strip()) != "ok":
                raise Failed(said or "no answer")
        return True

    def poses(self, seconds):
        """What TinkerGlass's hub sends to a mod that follows the head, for so long: [(w, x, y, z), the MCU's stamp in us, ...]."""
        folder = os.open(self.path(f"{DATA}/run/hub"), os.O_PATH)  # the path itself can be too long for a socket's address
        out, ends = [], time.monotonic() + seconds
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
                s.settimeout(5)
                s.connect(f"/proc/self/fd/{folder}/hub.sock")
                s.send(HUB.pack(HUB_MAGIC, 1, 1, 0, 0, 1) + b"tgemu".ljust(32, b"\0"))
                s.send(HUB.pack(HUB_MAGIC, 1, 2, 1, 0, 2))
                while time.monotonic() < ends:
                    data = s.recv(64)
                    if len(data) == HUB.size + IMU.size and data[6] == 0x82:
                        *turned, stamp, _, _ = IMU.unpack_from(data, HUB.size)
                        out.append((tuple(turned), stamp))
        except TimeoutError:
            raise Failed("the hub sends no head") from None
        finally:
            os.close(folder)
        return out

    def look(self):
        """The file with the newest JPEG, and the program that makes it. In memory, never on a disk."""
        with self.looking:
            if self.eye:
                return self.jpegs
            self.jpegs = memory("eye") / "jpeg"
            self.eye = child.start([BIN / "panel", "--eye", self.config["frame"], self.jpegs])
            self.until(lambda: self.jpegs.exists() and self.jpegs.stat().st_size > HEAD.size, 5, "the eye")
        return self.jpegs

    def blink(self):
        if self.eye:
            self.eye.kill()
            self.eye.wait()
            self.eye = None
            shutil.rmtree(self.jpegs.parent, ignore_errors=True)

    def pictures(self):
        """Each new JPEG; None while there is none."""
        had = None
        with open(self.look(), "r+b") as f:
            while True:
                f.seek(16)
                f.write(struct.pack("<q", time.clock_gettime_ns(time.CLOCK_MONOTONIC) // 1000))
                f.flush()
                f.seek(0)
                seq, _, n, _, _ = HEAD.unpack(f.read(HEAD.size))
                if seq in (had, 0) or seq % 2 or not n:
                    yield None
                    continue
                data = f.read(n)
                f.seek(0)
                if HEAD.unpack(f.read(HEAD.size))[0] == seq:
                    had = seq
                    yield data

    def picture(self, seconds=3):
        """The screen as it is now: a JPEG."""
        asked, newest = time.monotonic(), None
        for jpeg in self.pictures():
            newest = jpeg or newest  # the first can be of the last time that somebody looked
            if newest and time.monotonic() - asked > 0.3:
                return newest
            if time.monotonic() - asked > seconds:
                raise Failed("no picture")
            time.sleep(0.01)

    def snap(self, path):
        """Not of DJI's screen into this repository: its artwork stays out of it, wherever that would lead."""
        path = pathlib.Path(path).resolve()
        if self.config.get("private") and ROOT in path.parents:
            raise Failed(f"{self.ui}: no pictures of it in {ROOT}")
        time.sleep(0.1)
        path.write_bytes(self.picture())
        return path


def last():
    """The newest goggles that run here."""
    for config in sorted(RUNS.glob("2*/goggles.json"), reverse=True):
        if pathlib.Path(f"/proc/{json.loads(config.read_text())['net']}/ns/net").exists():
            return Seen(config.parent)
    raise SystemExit("no goggles are running: ./tgemu goggles")
