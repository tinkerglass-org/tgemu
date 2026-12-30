# SPDX-License-Identifier: AGPL-3.0-or-later
"""One pair of goggles on this PC, from outside: power, buttons, its shell, its files, its log. It is made by goggles/holder.py and lives
in runs/.
"""

import contextlib
import datetime
import json
import os
import pathlib
import queue
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

from chain import child
from chain.paths import BIN, ROOT, RUNS
from goggles.build import PLATFORM, SYSTEM
from goggles.seen import VENDOR, Failed, Seen, memory

SHELL_ENV = {"PATH": "/system/bin:/usr/bin:/bin", "LD_LIBRARY_PATH": "/system/lib64", "HOME": "/data", "TMPDIR": "/tmp"}


def new_folder(name="goggles"):
    folder = RUNS / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}-{name}"
    folder.mkdir(parents=True)
    return folder


class Machine(Seen):
    def __init__(self, folder=None, name="goggles", alone=True, uptime=20, video=None, memory_mb=None, clock=None, **flash):
        """alone: a network and a clock of its own. With a flight it shares both with the other parts, whose pictures carry times.
        memory_mb: all that its programs and its flash may take together. clock: what the goggles believe the time is, in seconds since
        1970. flash: vendor_mb, data_mb, seed (of what a cut leaves), image (what it has at first: save())."""
        self.folder = folder or new_folder(name)
        self.uptime = uptime if alone else None
        self.alone = alone
        self.dev = memory("dev")
        (self.folder / "dev").symlink_to(self.dev)
        how = {
            "dev": str(self.dev),
            "system": str(SYSTEM),
            "flash": str(BIN / "flash"),
            "alone": alone,
            "vendor_mb": 90,
            "data_mb": 1024,
            "video": video and str(video),
            **flash,
        }
        scope = "systemd-run --user --scope -q -p MemorySwapMax=0 -p OOMPolicy=continue -p"
        limit = [*scope.split(), f"MemoryMax={memory_mb}M"] if memory_mb else []
        if clock is not None:
            self.set_clock(clock)
        self.said = open(self.folder / "holder.txt", "ab")
        self.holder: Any = subprocess.Popen(
            [*limit, sys.executable, "-W", "ignore", "-m", "goggles.holder", str(self.folder), json.dumps(how, default=str)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.said,
            text=True,
            bufsize=1,
            cwd=ROOT,
            preexec_fn=lambda: child.libc.prctl(1, signal.SIGKILL),
        )
        self.panel = None
        self.pid = None
        self.lines = queue.Queue()
        threading.Thread(target=self.listen, daemon=True).start()
        self.heard("made")
        os.mkfifo(self.dev / "keys")
        (self.dev / "display").mkdir(exist_ok=True)
        (self.folder / "goggles.json").write_text(
            json.dumps(
                {
                    "ui": "standin",
                    "platform": str(PLATFORM),
                    "frame": str(self.dev / "frame"),
                    "keys": str(self.dev / "keys"),
                    "net": self.holder.pid,
                    "shares_net": not alone,
                    "enter": self.enter(user=""),
                    "root": f"/proc/{self.holder.pid}/root{self.folder}/root",
                    "can": ["power", "tap", "head", "flight", "sound", "app"],
                }
            )
        )
        self.panel = child.start([BIN / "panel", self.dev / "display", self.dev / "frame", *([video] if video else [])], stderr=self.said)
        super().__init__(self.folder)

    def listen(self):
        for line in self.holder.stdout:
            self.lines.put(line.split())
        self.lines.put(["gone", "0"])

    def heard(self, word, seconds=20):
        """The holder's next line, which has to start with it."""
        try:
            line = self.lines.get(timeout=seconds)
        except queue.Empty:
            line = ["nothing", "0"]
        if line[0] != word:
            raise Failed(f"the goggles did not say {word!r} but {line[0]!r}: {self.folder}/holder.txt")
        return int(line[1])

    def save(self, image):
        """The flash of goggles that are off, for others to start with."""
        part = pathlib.Path(f"{image}.{os.getpid()}")
        look = ["nsenter", "-t", str(self.holder.pid), "-U", "--preserve-credentials", "-m"]
        subprocess.run([*look, "tar", "--xattrs", "--xattrs-include=*", "-C", self.folder / "flash", "-cpf", part, "."], check=True)
        part.rename(image)

    def set_clock(self, seconds):
        """The wall clock of the goggles jumps, for all that runs there."""
        shift = struct.pack("<q", int((seconds - time.time()) * 1e9))
        with open(self.dev / "clock_shift", "r+b" if (self.dev / "clock_shift").exists() else "wb") as f:
            f.write(shift)

    # ---- power ----

    def boot(self, uptime=None):
        uptime = self.uptime if uptime is None else uptime
        self.holder.stdin.write(f"boot {'-' if uptime is None else uptime}\n")
        self.pid = self.heard("up")
        (self.folder / "pid").write_text(str(self.pid))
        self.until(lambda: (self.dev / "up").exists(), 20, "init to start")
        return self

    def cut(self):
        """The power goes: every process is killed at the same moment, and only what is on the flash stays (flash.c)."""
        self.holder.stdin.write("cut\n")
        return self.goes_down(20)

    def changed(self):
        """How many operations changed something on the flash since power-on."""
        self.holder.stdin.write("count\n")
        return self.heard("count")

    def cut_at(self, n):
        """The power will go at the nth change from now on. Wait for it with goes_down()."""
        self.holder.stdin.write(f"arm {n}\n")
        return self.heard("armed")

    def goes_down(self, seconds=30):
        """Waits for a reboot (10) or a switching off (11) that the goggles do by themselves."""
        end = self.heard("down", seconds)
        self.pid = None
        (self.folder / "pid").unlink(missing_ok=True)
        return end

    def close(self):
        with contextlib.suppress(OSError, ValueError):
            self.holder.stdin.close()
        try:
            self.holder.wait(5)
        except subprocess.TimeoutExpired:
            self.holder.kill()
        self.blink()
        if self.panel:
            self.panel.kill()
            self.panel.wait()
        self.keep()
        shutil.rmtree(self.dev, ignore_errors=True)
        (self.folder / "dev").unlink(missing_ok=True)

    def keep(self):
        """The logs that lie in /dev, into the run's folder."""
        with contextlib.suppress(OSError):
            (self.folder / "log").mkdir(exist_ok=True)
            for file in [*(self.dev / "log").glob("*"), *(self.dev / name for name in ("init.log", "init.txt", "buzzer", "mcu.log"))]:
                if file.exists():
                    shutil.copy(file, self.folder / "log" / file.name)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # ---- the root shell, as `adb shell` gives it ----

    def enter(self, *argv, user="-U --preserve-credentials"):
        own = ([] if self.uptime is None else ["-T"]) + (["-n"] if self.alone else [])
        env = [f"{k}={v}" for k, v in SHELL_ENV.items()]
        pid = f"$(cat {self.folder}/pid)"  # another one after each start: the shell looks it up
        line = f'exec nsenter -t {pid} {user} -m -p {" ".join(own)} -r -w env -i {" ".join(env)} "$@"'
        return ["sh", "-c", line, "enter", *argv]

    def sh(self, line, seconds=60, check=False):
        done = subprocess.run(
            self.enter("/system/bin/sh", "-c", f"umask 000; {line}"), capture_output=True, text=True, timeout=seconds, check=False
        )
        if check and done.returncode:
            raise Failed(f"{line}: {done.returncode} {done.stdout}{done.stderr}")
        return done

    def tgd(self, *words, seconds=60):
        return self.sh(f"{VENDOR}/current/bin/tgd {' '.join(words)}", seconds)

    def processes(self):
        """{pid in the goggles: its command line}"""
        out = self.sh("for p in /proc/[0-9]*; do echo \"${p#/proc/} $(tr '\\0' ' ' < $p/cmdline)\"; done").stdout
        return {
            int(line.split()[0]): line.split(" ", 1)[1].strip()
            for line in out.splitlines()
            if " " in line and line.split(" ", 1)[1].strip()
        }

    @staticmethod
    def until(true, seconds, what):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if got := true():
                return got
            time.sleep(0.05)
        raise Failed(f"waited {seconds} s for {what}")

    # ---- what only these can: turn the head, connect a drone (init.py, serve_control) ----

    def ask(self, **line):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(3)
            s.connect(str(self.dev / "socket/rig"))
            s.sendall(json.dumps(line).encode() + b"\n")
            return s.recv(10) == b"ok\n"
