# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reads a run's log: who is alive, what flows on each link, how old it is. The page, the check and the reports use this."""

import collections
import json
import statistics
from typing import Any

DRONE = {"position", "attitude", "mode", "battery", "height", "climb", "pressure", "gps time"}
# Before the relay every type travels. After it only these do.
RELAYED = DRONE - {"climb", "pressure", "gps time"}
# (part, link in, link out, what it has to pass on)
THROUGH = (
    ("receiver", "uart", "air", DRONE),
    ("module", "air", "bay", DRONE),
    ("radio", "bay", "usb", RELAYED),
    ("board", "usb", "wifi", RELAYED),
)
WINDOW = 3.0
AGAIN = 4.0  # the same bytes twice within this time: nobody can tell which one arrived


def read(path):
    with open(path) as lines:
        for line in lines:
            if line.endswith("\n"):
                yield json.loads(line)


class Origins:
    """When a frame left the drone, found by its bytes."""

    def __init__(self):
        self.seen = {}

    def left(self, digest, t):
        times = self.seen.setdefault(digest, collections.deque(maxlen=2))
        times.append(t)
        if len(self.seen) > 20000:
            for old in list(self.seen)[:5000]:
                del self.seen[old]

    def age(self, digest, t):
        """Seconds since it left; None if it never did, or if two of the same left lately."""
        times = self.seen.get(digest)
        if not times or (len(times) == 2 and times[1] - times[0] < AGAIN):
            return None
        return t - times[-1]


class Chain:
    """Everything the page shows, from the log's lines in order."""

    def __init__(self, config):
        self.config = config
        self.hops: Any = {name: {"down": collections.deque(), "sticks": (0, 0, 0), "set": {"on": True}} for name in config["hops"]}
        self.parts = dict.fromkeys(config["parts"], "off")
        self.since = dict.fromkeys(config["parts"], 0.0)
        self.set = {}
        self.origins = Origins()
        self.link = self.truth = self.module = None
        self.settings, self.trouble = {}, None

    def take(self, e):
        """Notes one line. A frame from the drone comes back with its age."""
        t = e["t"]
        if "hop" in e and "ev" not in e:
            return self.frame(e, t)
        kind = e.get("ev")
        if kind == "truth":
            self.truth = e
        elif kind == "part":
            self.parts[e["part"]], self.since[e["part"]] = e["state"], t
        elif kind == "set":
            self.note_set(e, t)
        elif kind == "module":
            self.module = e["name"]
        elif kind == "setting":
            self.settings[e["name"]] = e["value"]
        elif kind == "trouble":
            self.trouble = e["text"]
        return e

    def note_set(self, e, t):
        new = {k: v for k, v in e.items() if k not in ("t", "ev", "hop")}
        if "hop" not in e:
            self.set.update(new)
            return
        hop = self.hops[e["hop"]]
        hop["set"].update(new)
        if "on" in new:
            hop["changed"] = t

    def frame(self, e, t):
        hop = self.hops[e["hop"]]
        if e["type"] == "sticks":
            hop["sticks"] = (t, e["n"], e["lost"])
            return e
        if e["way"] != "down":
            return e
        if e["hop"] == "uart":
            self.origins.left(e["hash"], t)
        if e["type"] == "link" and e["hop"] == "bay":
            self.link = {"t": t, "up": e["up"], "down": e["down"], "rssi": e["rssi"]}
        age = self.origins.age(e["hash"], t) if e["type"] in DRONE else None
        hop["down"].append((t, e["type"], e["drop"], age))
        while hop["down"][0][0] < t - WINDOW:
            hop["down"].popleft()
        return {**e, "age": age}

    def recent(self, name, now, types=None):
        return [f for f in self.hops[name]["down"] if f[0] > now - WINDOW and (types is None or f[1] in types)]

    def wire(self, name, now):
        """State of one link: flowing, late, cut, or idle when nothing comes in at its near end."""
        frames = self.recent(name, now, DRONE)
        through = [f for f in frames if not f[2]]
        ages = [f[3] for f in through if f[3] is not None]
        out = {
            "rate": len(through) / WINDOW,
            "age": statistics.median(ages) if ages else None,
            "lost": sum(f[2] == "loss" for f in frames) / len(frames) if frames else 0,
            "types": {},
        }
        for kind in ("attitude", "position"):
            out["types"][kind] = sum(f[1] == kind for f in through) / WINDOW
        out["state"] = self.wire_state(name, now, frames, through, out["age"])
        return out

    def wire_state(self, name, now, frames, through, age):
        dropped = [f[0] for f in self.hops[name]["down"] if f[2] in ("cut", "loss") and f[0] > now - WINDOW]
        passed = [f[0] for f in self.hops[name]["down"] if not f[2] and f[0] > now - WINDOW]
        t, sticks, lost = self.hops[name]["sticks"]
        stopped = sum(at > max(passed, default=0) for at in dropped)
        if stopped >= 3 or (now - t < 1 and lost and not sticks):
            return "cut"
        silent = now - through[-1][0] if through else WINDOW
        if silent > 1.5:
            return "cut" if stopped else "idle"
        return "late" if silent > 0.7 or (age and age > 0.5) else "flowing"

    def air_inside(self, now, uart, bay):
        """The real ELRS keeps its radio packets to itself: judge them by what goes in and what comes out."""
        out = {**bay, "types": {}, "rate": None, "lost": 0, "link": self.link}
        live = self.parts["receiver"] == self.parts["module"] == "on"
        if bay["rate"] and bay["state"] != "idle":
            return {**out, "state": "flowing" if bay["state"] == "cut" else bay["state"]}
        fed = uart["state"] in ("flowing", "late")
        settled = now - max(self.since["receiver"], self.since["module"]) > 4
        return {**out, "state": "cut" if live and fed and settled and bay["state"] != "cut" else "idle"}

    def silent(self, name, near, far, types, now, wires):
        """A part that gets frames and hands nothing on."""
        if self.parts.get(name) != "on" or now - self.since[name] < 3 or wires[near]["state"] not in ("flowing", "late"):
            return False
        came = [f for f in self.recent(near, now, types) if not f[2] and f[0] > self.since[name]]
        return len(came) >= 3 and not self.recent(far, now, types)

    def look(self, now):
        wires = {name: self.wire(name, now) for name in self.hops if name != "air" or not self.config["air_inside"]}
        if self.config["air_inside"]:
            wires["air"] = self.air_inside(now, wires["uart"], wires["bay"])
        parts = {name: {"state": state} for name, state in self.parts.items()}
        for name, near, far, types in THROUGH:
            if (
                name in parts
                and near in wires
                and far in wires
                and not ("air" in (near, far) and self.config["air_inside"])
                and self.silent(name, near, far, types, now, wires)
            ):
                parts[name]["state"] = "silent"
        for name, hop in self.hops.items():
            wires[name]["on"] = hop["set"]["on"]
            wires[name]["loss"] = hop["set"].get("loss", 0)
            wires[name]["delay"] = hop["set"].get("delay", 0)
        fresh = self.link and now - self.link["t"] < 2
        return {
            "t": now,
            "wires": wires,
            "parts": parts,
            "set": self.set,
            "link": self.link if fresh else None,
            "module": self.module,
            "settings": self.settings,
            "trouble": self.trouble,
            "truth": self.truth,
        }
