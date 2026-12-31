# SPDX-License-Identifier: AGPL-3.0-or-later
"""PC Display on this PC: its real bridge, with the null decoder (-N) or with our display and decoder (apps/display.py), the platform's own
hub (core.hub) with a made-up MCU as the IMU, and a PC that speaks the panel's protocol v4 over TCP in the place of the USB link.
"""

import itertools
import json
import os
import pathlib
import shutil
import subprocess
from typing import Any

from apps.common import PROGRAMS, free_port, wait_for
from chain.paths import ROOT

NODE = shutil.which("node")


NEWER = PROGRAMS / "pcdisplay/pcdisplay_bridge_host"  # of [source.pcdisplay]
OWN = os.environ.get("TGEMU_PCDISPLAY")  # another build of the bridge, for all the tests here
REFRESH = 512  # in Info's flags: it hands its pictures over once a refresh, and reports those that were seen


class PCBridge:
    """display: an apps.display.Display to show pictures on; without one it has its null decoder, which says "shown" at once.
    panel_hz: a bridge that knows it gives the null decoder a panel of its own. program: another build of the bridge."""

    def __init__(self, root, extra_args=(), display=None, panel_hz=None, program=PROGRAMS / "pcdisplay_bridge_host"):
        self.display, self.program = display, OWN or program
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        for d in ("data/tinkerglass/run/hub", "data/tinkerglass/run/pcdisplay", "log", "vendor/tinkerglass/current/core/bin"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.hub_bin = self.root / "vendor/tinkerglass/current/core/bin/tinkerglass_hub"
        if not self.hub_bin.exists():
            shutil.copy2(PROGRAMS / "tinkerglass_hub", self.hub_bin)
        self.env = {
            **os.environ,
            "TG_ROOT": str(self.root),
            "TG_RUN_ROOT": str(self.root / "data/tinkerglass/run"),
            "TG_RUN_DIR": str(self.root / "data/tinkerglass/run/pcdisplay"),
        }
        if panel_hz:
            self.env["TG_PANEL_HZ"] = str(panel_hz)
        if display:
            self.env |= display.env
            # what core.display answers when a mod asks it to hide the goggles' own picture
            (self.root / "data/tinkerglass/run/display").mkdir(parents=True, exist_ok=True)
            (self.root / "data/tinkerglass/run/display/gui_hidden").write_text("alpha=0\n")
        self.hub: Any = None
        self.bridge: Any = None
        self.port = free_port()
        self.extra_args = list(extra_args)
        self.hub_out = open(self.root / "hub.log", "wb")
        self.bridge_out = open(self.root / "bridge.stderr", "wb")

    def start(self):
        self.hub = subprocess.Popen([str(PROGRAMS / "tinkerglass_hub")], env=self.env, stdout=self.hub_out, stderr=self.hub_out)
        self.ready = self.root / "data/tinkerglass/run/pcdisplay/ready"
        sock = self.root / "data/tinkerglass/run/hub/hub.sock"
        if not wait_for(lambda: sock.exists(), 5):
            raise RuntimeError("hub did not make hub.sock: " + self.hub_log()[-300:])
        null = [] if self.display else ["-N"]
        args = [str(self.program), *null, "-p", str(self.port), "-l", str(self.root / "bridge.log"), *self.extra_args]
        self.bridge = subprocess.Popen(args, env=self.env, stdout=self.bridge_out, stderr=self.bridge_out)
        if not wait_for(lambda: self.ready.exists() or (self.bridge.poll() is not None), 5):
            raise RuntimeError("bridge not ready: " + self.log()[-500:])
        if self.bridge.poll() is not None:
            raise RuntimeError(f"bridge exited {self.bridge.returncode}: {self.log()[-500:]}")
        return self

    def log(self):
        p = self.root / "bridge.log"
        return p.read_text(errors="replace") if p.exists() else ""

    def hub_log(self):
        p = self.root / "hub.log"
        return p.read_text(errors="replace") if p.exists() else ""

    def mcu(self):
        p = self.root / "mcu"
        return p.read_text().strip() if p.exists() else ""

    def stop(self):
        for p in (self.bridge, self.hub):
            if p and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
        self.hub_out.close()
        self.bridge_out.close()


def client(port, *args, timeout=30):
    r = subprocess.run(
        [str(NODE), str(ROOT / "apps/pcdisplay_client.mjs"), f"--port={port}", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(ROOT),
    )
    data: dict[str, Any]
    try:
        data = json.loads(r.stdout.splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        data = {"ok": False, "raw": r.stdout[-300:], "stderr": r.stderr[-300:]}
    data["exit"] = r.returncode
    if r.stderr.strip():
        data["stderr"] = r.stderr[-300:]
    return data


def part_of(values, share):
    values = sorted(values)
    return values[min(len(values) - 1, int(share * len(values)))] if values else None


def longest(times):
    """The longest time without one, in ms, of times in us."""
    return max((b - a for a, b in itertools.pairwise(times)), default=0) / 1e3


class Trace:
    """What `client(..., "--trace=FILE")` wrote. Client and bridge have the same clock here, so an age needs no guess."""

    OLD_MS = 45

    def __init__(self, path):
        said = json.loads(pathlib.Path(path).read_text())
        self.pictures = said["pictures"]  # [picture of the clip, taken, sent, shown, reported], us; 0: never
        self.start = said["start"]  # a picture's own time counts from here
        self.poses = said["poses"]  # [sampled, arrived]
        self.shown = [one for one in self.pictures if one[3]]
        self.ages = [(shown - taken) / 1e3 for _, taken, _, shown, _ in self.shown]

    def old(self):
        """Pictures that were older than OLD_MS when they were shown."""
        return sum(age > self.OLD_MS for age in self.ages)

    def summary(self):
        poses = [arrived for _, arrived in self.poses]
        return {
            "sent": len(self.pictures),
            "never_shown": len(self.pictures) - len(self.shown),
            "age_ms": [round(part_of(self.ages, share) or 0, 1) for share in (0.5, 0.95, 0.99, 1)],
            "old": self.old(),
            "longest_without_picture_ms": round(longest([one[3] for one in self.shown]), 1),
            "longest_without_pose_ms": round(longest(poses), 1),
        }
