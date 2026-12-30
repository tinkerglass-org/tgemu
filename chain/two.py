# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu two: the same flight with one thing changed, both at the same time, and how far they are apart.

Without --a and --b the two are equal: what still differs then is what this emulation cannot repeat, and no change smaller than that
is worth anything.
"""

import asyncio
import concurrent.futures
import json
import math
import subprocess
import sys

from chain import panel, run, stored, trace
from chain.alone import isolate
from chain.paths import ROOT

FLOWS = ("attitude", "position")


async def flight(scenario, changes, seconds, alone):
    async with run.running(scenario, changes, alone=alone) as live:
        for _ in range(seconds):
            await asyncio.sleep(1)
            if any(e.get("phase") == "done" for e in trace.read(live.folder / "log.jsonl")):
                break
        return live.folder.name, panel.HEAD.unpack_from(panel.video(live.folder))[3]


def one(scenario, changes, seconds):
    alone = isolate()
    print(json.dumps(asyncio.run(flight(scenario, changes, seconds, alone))))
    return 0


def share(values, p):
    return sorted(values)[int(p * (len(values) - 1))] if values else float("nan")


def armed(whole):
    return next((m[0] for m in whole["marks"] if m[1] == "armed"), 0)


def flown(run):
    """Where the drone was, from the moment it was armed: {seconds: metres east and north of home}."""
    start, home = armed(run), next(s["truth"]["home"] for s in run["states"] if s["truth"])
    east = 111195 * math.cos(math.radians(home[0]))
    return {round(t - start, 1): ((lon - home[1]) * east, (lat - home[0]) * 111195) for t, lat, lon in run["path"]}


def telemetry(run):
    """What reached the goggles after arming: {kind: [frames a second, median age in ms]}."""
    start, out = armed(run), {}
    for kind in FLOWS:
        got = [f for f in run["frames"] if f[1] == "wifi" and f[2] == kind and not f[3] and f[0] > start]
        out[kind] = [len(got) / max(1, run["seconds"] - start), 1000 * share([f[4] for f in got if f[4] is not None], 0.5)]
    return out


def compare(names):
    """How far apart two stored runs are."""
    runs = [stored.whole(name) for name in names]
    way_a, way_b = map(flown, runs)
    metres = [math.dist(at, way_b[t]) for t, at in way_a.items() if t in way_b and t > 0]
    return {"names": names, "metres": [share(metres, 0.5), share(metres, 0.95)], "runs": [telemetry(run) for run in runs]}


def show(pairs):
    for p in pairs:
        print(
            f"the drones are {p['metres'][0]:.1f} m apart, 95 % under {p['metres'][1]:.1f} m   /?run={p['names'][0]}&with={p['names'][1]}"
        )
        for letter, got in zip("AB", p["runs"], strict=True):
            print(f"  {letter}  " + ", ".join(f"{kind} {rate:.1f}/s {age:.0f} ms old" for kind, (rate, age) in got.items()))
    print(f"to see one: ./tgemu page {pairs[-1]['names'][0]}, then its address with the part after / above")


def two(scenario, base, a, b, seconds, times):
    program = [sys.executable, ROOT / "tgemu", "two", scenario, "--seconds", str(seconds), "--flight"]

    def pair(seed):
        both = {"seed": seed, **base}
        going = [subprocess.Popen([*program, json.dumps(both | own)], stdout=subprocess.PIPE, text=True) for own in (a, b)]
        return [json.loads(process.communicate()[0]) for process in going]

    pairs = []
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        for n, said in enumerate(pool.map(pair, range(1, times + 1)), 1):
            if any(late >= 10 for _, late in said):
                print(f"pair {n} left out: this computer was too busy, pictures were late", flush=True)
                continue
            pairs.append(compare([name for name, _ in said]))
    if pairs:
        show(pairs)
    return not pairs
