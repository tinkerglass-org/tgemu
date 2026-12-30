# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu check: one made-up flight through every link, then each link cut in turn. It has to show there and nowhere else."""

import asyncio
import json
import time

from chain import run, trace
from chain.alone import isolate

PATIENCE = 8.0


class Watch:
    """Follows the log of a live run, as the page does."""

    def __init__(self, live):
        self.live = live
        self.chain = trace.Chain(json.loads((live.folder / "run.json").read_text()))
        self.file = open(live.folder / "log.jsonl")
        self.rest = ""

    def look(self):
        *lines, self.rest = (self.rest + self.file.read()).split("\n")
        for line in lines:
            self.chain.take(json.loads(line))
        return self.chain.look(time.monotonic() - self.live.start)

    def leaks(self, hop, cut_at):
        """What crossed a link that was cut. A moment later: some was still under way."""
        kinds = sorted({f[1] for f in self.chain.hops[hop]["down"] if not f[2] and f[0] > cut_at + 0.3})
        return [f"{', '.join(kinds)} got through"] if kinds else []

    async def until(self, right, patience=PATIENCE):
        """Waits until `right` finds nothing wrong, twice in a row. Returns what is still wrong, and the seconds it took."""
        began, good = time.monotonic(), 0
        while True:
            wrong = right(self.look())
            good = 0 if wrong else good + 1
            took = time.monotonic() - began
            if good == 2 or took > patience:
                return wrong, took
            await asyncio.sleep(0.1)


def states(seen):
    return {**{k: w["state"] for k, w in seen["wires"].items()}, **{k: p["state"] for k, p in seen["parts"].items()}}


def all_flows(seen):
    return [f"{k} is {s}" for k, s in states(seen).items() if s not in ("flowing", "on")]


def only_cut(hop):
    def right(seen):
        now = states(seen)
        wrong = [] if now[hop] == "cut" else [f"{hop} is {now[hop]}, not cut"]
        bad = [k for k, s in now.items() if k != hop and s in ("cut", "silent", "dead")]
        return wrong + [f"{k} is {now[k]} though only {hop} is cut" for k in bad]

    return right


def only_off(part):
    def right(seen):
        now = states(seen)
        wrong = [] if now[part] == "off" else [f"{part} is {now[part]}, not off"]
        return wrong + [f"{k} is {s} though only {part} is off" for k, s in now.items() if s in ("cut", "silent", "dead")]

    return right


def check(scenario):
    return asyncio.run(all_checks(scenario, isolate()))


async def wait_phase(folder, phase, limit):
    path = folder / "log.jsonl"
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if path.exists() and f'"phase":"{phase}"' in path.read_text():
            return True
        await asyncio.sleep(0.2)
    return False


async def all_checks(scenario, alone):
    failed = 0

    def report(what, wrong, took):
        nonlocal failed
        failed += bool(wrong)
        print(f"{'FAIL' if wrong else 'ok  '} {what:24s} {took:4.1f} s  {'; '.join(wrong)}", flush=True)

    # Few seconds between two frames of a kind, so that a cut shows soon
    changes = {"ratio": "1:4"}
    piloted = run.load(scenario)["set"].get("pilot") is True
    if piloted:
        changes["hover_seconds"] = 60
    async with run.running(scenario, changes, alone=alone) as live:
        watch = Watch(live)
        patience = 60 if live.config["parts"]["goggles"]["word"] in ("platform",) else 25 if live.air_inside else PATIENCE
        report("everything flows", *await watch.until(all_flows, patience))
        await live.control({"part": "drone", "on": False})
        report("drone off", *await watch.until(only_off("drone")))
        await live.control({"part": "drone", "on": True})
        report("drone on", *await watch.until(all_flows, patience))
        if "board" in live.parts:
            await live.control({"part": "board", "on": False})
            report("board off", *await watch.until(only_off("board")))
            await live.control({"part": "board", "on": True})
            report("board on", *await watch.until(all_flows, patience))
        if piloted and not await wait_phase(live.folder, "hover", 150):
            report("pilot hover", ["no hover phase in 150 s"], 150)
        for hop in sorted(live.hops, key=lambda hop: hop == "bay"):  # last, see below
            await live.control({"hop": hop, "on": False})
            cut_at = time.monotonic() - live.start
            wrong, took = await watch.until(only_cut(hop))
            # It has to stay that way: what was still under way settles, and nothing else may turn red
            await asyncio.sleep(1.0 if live.air_inside else 0.4)
            report(f"{hop} cut", wrong or only_cut(hop)(watch.look()) + watch.leaks(hop, cut_at), took)
            await live.control({"hop": hop, "on": True})
            if hop == "bay" and live.air_inside:
                # ELRS often does not find back after 1 to 4 s without the radio: start both ends again
                for on in (False, True):
                    for part in ("receiver", "module"):
                        await live.control({"part": part, "on": on})
            report(f"{hop} back", *await watch.until(all_flows, patience))
    print("FAILED" if failed else "all good", f"  {live.folder}")
    return 1 if failed else 0
