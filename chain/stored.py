# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stored runs for the page: all of one at once, the list of the last ones, and their pictures drawn again."""

import functools
import json
import re
import struct
import subprocess
import threading

from chain import run, trace
from chain.paths import BIN, ROOT, RUNS
from chain.story import Story, marks

NAME = re.compile(r"[\w.-]+")
LOOK = 0.25  # s between two states of the chain, as often as the page shows them
LAST = 30
CAMERA = BIN / "camera"
LINKS = {"uart": "Serial", "air": "ELRS", "bay": "Module bay", "usb": "USB", "wifi": "Wi-Fi"}


def frames_of(e):
    """What the page draws of one line of the log: ("frames" or "path", list)."""
    if e.get("way") == "down" and e["type"] not in ("sticks", "timing"):
        age = e.get("age")
        yield "frames", [e["t"], e["hop"], e["type"], e["drop"], age and round(age, 4), e.get("down")]
    elif e.get("ev") == "truth":
        yield "path", [e["t"], e["lat"], e["lon"]]


def folder(name):
    path = RUNS / name
    if not NAME.fullmatch(path.name) or not (path / "run.json").exists():
        raise FileNotFoundError(name)
    return path


@functools.lru_cache(6)
def whole(name):
    """Everything the page shows of a run, at once."""
    path = folder(name)
    config = json.loads((path / "run.json").read_text())
    chain, story = trace.Chain(config), Story()
    out = {"frames": [], "path": []}
    states, cuts, armed, piloted, t = [], [], None, None, 0
    was = {}

    def look(now):
        state = json.loads(json.dumps(chain.look(now)))
        states.append(state)
        for hop, w in state["wires"].items():
            if w["state"] == "cut" and was.get(hop) != "cut":
                cuts.append([round(now, 2), "cut", f"{LINKS[hop]} lost"])
            was[hop] = w["state"]

    for e in trace.read(path / "log.jsonl"):
        t = max(t, e["t"])
        while len(states) * LOOK < e["t"]:
            look(len(states) * LOOK)
        e = chain.take(e)
        story.take(e)
        if piloted is None and e.get("ev") == "pilot" and e["phase"] == "ground":
            piloted = e["t"]
        if armed is None and e.get("ev") == "truth" and e.get("armed"):
            armed = e["t"]
        for kind, item in frames_of(e):
            out[kind].append(item)
    if piloted is not None or config["set"].get("pilot"):  # a pilot's flight counts as armed when he arms, if he ever does
        armed = piloted
    out["pictures"] = [[round(pose[0] / 1e6 - config["start"], 3), number] for number, pose in sorted(poses(name).items())[::2]]
    for items in out.values():
        items.sort(key=lambda x: x[0])
    return {
        "name": name,
        "config": config,
        "seconds": round(t, 2),
        **out,
        "states": states,
        "look": LOOK,
        "story": story.bins,
        "marks": marks(story.bins, armed, cuts),
        "drawn": bool(poses(name)) and CAMERA.exists(),
    }


def short(path):
    """One line of the list. Kept beside the log, since reading a whole log takes a moment."""
    kept = path / "short.json"
    if kept.exists():
        return json.loads(kept.read_text())
    config = json.loads((path / "run.json").read_text())
    own = {} if not (ROOT / f"scenarios/{config['scenario']}.toml").exists() else run.load(config["scenario"], check=False)["set"]
    story, t = Story(), 0
    for e in trace.read(path / "log.jsonl"):
        story.take(e)
        t = e["t"]
    line = {
        "name": path.name,
        "scenario": config["scenario"],
        "at": config["at"],
        "seconds": round(t),
        "set": {k: v for k, v in config["set"].items() if own.get(k) != v},
        "highest": max((height for _, height in story.bins), default=None),
    }
    kept.write_text(json.dumps(line))
    return line


def last(but=None):
    """The last runs that have ended, newest first."""
    out = []
    for path in sorted(RUNS.glob("2*"), key=lambda p: p.name, reverse=True):
        if len(out) == LAST:
            break
        if path.name == but or not (path / "log.jsonl").exists() or run.answers(path / "ctl.sock"):
            continue
        try:
            out.append(short(path))
        except (ValueError, KeyError, OSError):  # one from an older version, or cut off by a crash
            continue
    return out


@functools.lru_cache(6)
def poses(name):
    """{number of a picture: where it was taken}. A frozen picture has the pose of the one before it."""
    out = {}
    for e in trace.read(folder(name) / "log.jsonl"):
        if e.get("ev") == "cam":
            out.update((p[0], p[1:]) for p in e["poses"])
    return out


class Again:
    """The camera's program, which draws a stored picture from its pose; one for all pages."""

    def __init__(self):
        self.lock, self.process = threading.Lock(), None

    def draw(self, name, number):
        known = poses(name)
        pose = known.get(number)
        if not pose:
            raise FileNotFoundError(number)
        # Those before and after it bend the picture as the rolling shutter did
        near = sorted({tuple(known[n]) for n in range(number - 3, number + 4) if n in known and abs(known[n][0] - pose[0]) < 45000})
        line = f"{pose[8]} {pose[9]} {len(near)} " + " ".join(f"{(p[0] - pose[0]) / 1e6:.6f} " + " ".join(map(str, p[1:8])) for p in near)
        with self.lock:
            if not self.process or self.process.poll() is not None:
                self.process = subprocess.Popen([CAMERA, "again"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            assert self.process.stdin and self.process.stdout
            self.process.stdin.write(line.encode() + b"\n")
            self.process.stdin.flush()
            (size,) = struct.unpack("<I", self.process.stdout.read(4))
            return self.process.stdout.read(size)


again = Again()
