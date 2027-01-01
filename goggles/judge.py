# SPDX-License-Identifier: AGPL-3.0-or-later
"""Are these goggles all right? From the platform's own files, its log and the screen, never from what the programs claim of themselves."""

import hashlib
import pathlib
import re
import struct
import threading
import time

from goggles import tg
from goggles.seen import DATA, VENDOR

PLANE, UI_PLANES = 144, (5, 6)


def ui_shown(machine):
    """Is there a picture of a UI on the screen? From the panel's planes (goggles/ui/rig.h), as it was measured on the goggles."""
    folder = machine.dev / "display"
    try:
        planes = (folder / "panel").read_bytes()[: 8 * PLANE]
    except OSError:
        return False
    for n in UI_PLANES:
        one = planes[n * PLANE : (n + 1) * PLANE]
        name = one[72:].split(b"\0")[0].decode()
        if one[4:8] != bytes(4) and name and (folder / pathlib.PurePath(name).name).exists():
            return True
    return False


class Dark:
    """When was no picture of a UI on the screen?"""

    def __init__(self, machine):
        self.m, self.gaps, self.since, self.lit, self.on = machine, [], None, None, True
        self.thread = threading.Thread(target=self.look, daemon=True)
        self.thread.start()

    def look(self):
        while self.on:
            now, there = time.monotonic(), ui_shown(self.m)
            if there and self.since:
                self.gaps.append(round(now - self.since, 1))
            self.since = None if there else self.since or now
            self.lit = (self.lit or now) if there else None
            time.sleep(0.02)

    def ends(self, seconds=20, stays=2):
        """Waits for a gap and then a picture that stays. Gives the gaps in seconds, the last one also if it has not ended."""
        end = time.monotonic() + seconds
        while time.monotonic() < end and not (self.gaps and self.lit and time.monotonic() - self.lit > stays):
            time.sleep(0.05)
        self.on = False
        self.thread.join()
        return [*self.gaps, *([round(time.monotonic() - self.since, 1)] if self.since else [])]


class Trial:
    """One case on one pair of goggles: what went wrong, and what is worth knowing."""

    def __init__(self, machine, dice):
        self.m, self.dice = machine, dice
        self.faults, self.notes = [], []

    def expect(self, true, fault):
        if not true:
            self.faults.append(fault)
        return true

    def note(self, text):
        self.notes.append(text)

    # ---- the screen ----

    def pictures(self):
        with open(self.m.dev / "frame", "rb") as f:
            return struct.unpack("<II", f.read(8))[1]

    def answers(self, seconds=3):
        """Does the UI that is there react to a button? OK opens the menu, BACK closes it."""
        had = self.pictures()
        self.m.press("OK")
        end = time.monotonic() + seconds
        while self.pictures() == had and time.monotonic() < end:
            time.sleep(0.02)
        came = self.pictures() != had
        time.sleep(0.2)
        self.m.press("BACK", "BACK")
        return came

    def ui_comes(self, seconds=12, when=""):
        end, since = time.monotonic() + seconds, None
        while time.monotonic() < end:
            # a picture that stays, not DJI's short one. No button before it: BACK at power-on makes TinkerGlass leave the mods off
            since = (since or time.monotonic()) if ui_shown(self.m) else None
            if since and time.monotonic() - since > 0.6 and self.answers(1):
                return True
            time.sleep(0.05)
        self.faults.append(f"no UI {seconds} s {when}".rstrip())
        return False

    # ---- what is installed ----

    def current(self):
        try:
            return self.m.path(f"{VENDOR}/current").readlink().name
        except OSError:
            return None

    def versions(self):
        folder = self.m.path(VENDOR)
        return sorted(p.name for p in folder.iterdir() if p.name.startswith("v")) if folder.exists() else []

    def leftovers(self):
        folder = self.m.path(VENDOR)
        known = ("current", "boot.rc", *self.versions())
        return sorted(p.name for p in folder.iterdir() if p.name not in known) if folder.exists() else []

    def whole(self, *allowed, when=""):
        """The version that `current` names is one of these (None: nothing installed), with every file as its index says."""
        name = self.current()
        if name is None:
            return self.expect(None in allowed, f"nothing is installed {when}")
        kind = re.sub(r"^v[\d.]+-(\w+)-.*", r"\1", name)
        self.expect(kind in allowed, f"{name} is current {when}, expected one of {allowed}")
        folder = self.m.path(f"{VENDOR}/{name}")
        try:
            lines = (folder / "index").read_text().splitlines()
        except OSError:
            return self.expect(False, f"{name} has no index {when}")
        files = [line.split() for line in lines if line.startswith("file ")]
        self.expect(len(files) > 15, f"the index of {name} is short {when}")
        for _, path, _, _, sha, size in files:
            file = folder / path
            data = file.read_bytes() if file.exists() else b""
            if len(data) != int(size) or hashlib.sha256(data).hexdigest() != sha:
                self.expect(False, f"{path} of {name} is damaged {when}")
        rc = next((line.split()[1] for line in lines if line.startswith("rc ")), None)
        if rc and self.m.read(f"{VENDOR}/boot.rc") != (folder / rc).read_text():
            self.note(f"boot.rc is not that of {kind} {when}")
        return True

    def settings(self, when=""):
        """Every file of settings can be read as key=value lines."""
        folder = self.m.path(f"{DATA}/config")
        for file in folder.glob("*.conf") if folder.exists() else []:
            text = file.read_text(errors="replace")
            bad = [line for line in text.splitlines() if line and not line.startswith("#") and "=" not in line]
            self.expect(text.strip("\0 \n") and not bad and "\0" not in text, f"{file.name} is damaged {when}: {text[:60]!r}")

    def read_only(self, when=""):
        with open("/proc/self/mountinfo"):
            pass
        text = self.m.sh("grep ' /vendor ' /proc/mounts").stdout
        self.expect(" ro," in text, f"/vendor can be written {when}")

    # ---- the session ----

    def wait(self, true, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if true():
                return True
            time.sleep(0.1)
        return False

    def becomes_healthy(self, seconds=80, when=""):
        return self.expect(self.wait(self.m.healthy, seconds), f"not healthy {seconds} s {when}: {self.why()}")

    def why(self):
        lines = [line for line in self.m.log().splitlines() if re.search(r" [EW] ", line)]
        return " | ".join(line[25:145] for line in lines[-3:])

    def stock(self, seconds, when=""):
        """The mods are gone, DJI's UI (our stand-in for it) is back and works."""
        back = self.wait(lambda: not self.m.session() and self.m.read("/dev/props/init.svc.dji_glasses") == "running", seconds)
        self.expect(back, f"the stock UI is not back {seconds} s {when}")
        return back and self.ui_comes(when=when)

    def tg(self, *words, seconds=200, ok=True):
        done = tg.run(self.m, *words, seconds=seconds)
        text = " ".join((done.stdout + done.stderr).split())
        if ok:
            self.expect(done.returncode == 0, f"tg {' '.join(words[:3])}: {done.returncode} {text[-200:]}")
        return done.returncode, text

    def push(self, version, ok=True, **more):
        return self.tg("dev", "push", f"--bundle={tg.RIG}/bundle-{version}.zip", "--yes", ok=ok, **more)
