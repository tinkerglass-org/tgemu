# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu measure: frames a second and their age across the real ELRS, one setting changed at a time.

Each case is a run of its own in a process of its own. Its result is computed from the log alone.
"""

import asyncio
import collections
import json
import math
import os
import statistics
import subprocess
import sys
import time
from typing import Any

from chain import check, run, trace
from chain.alone import isolate
from chain.paths import ROOT, RUNS

SETTLE, FADE = 12.0, 8.0  # s: in flight, and used to the weak link
WEAK = 48  # dB in the way at 50 m: about 80 % of the packets are heard
LITTLE = {"baro": False, "vario": False, "height": False, "battery": False}
RATIOS = ("1:16", "1:8", "1:4")
CASES: list[dict[str, Any]] = [
    {"name": f"{what} {ratio}", "what": what, "ratio": ratio, "set": set_, "weak": weak}
    for what, set_, weak in (
        ("everything", {}, 0),
        ("everything, weak link", {}, WEAK),
        ("without climb (telemetry_disabled_vario)", {"vario": False}, 0),
        ("attitude, position and mode only", LITTLE, 0),
        ("without climb and height, barometer kept", {"vario": False, "height": False}, 0),
    )
    for ratio in RATIOS
]


async def fly(case, seconds, alone):
    """Runs one case and returns its folder and the seconds of the log that count."""
    async with run.running("radio", {"ratio": case["ratio"], **case["set"]}, alone=alone) as live:
        watch = check.Watch(live)
        wrong, _ = await watch.until(check.all_flows, 40)
        if wrong:
            raise SystemExit(f"{case['name']}: {'; '.join(wrong)}")
        if watch.chain.settings.get("Telem Ratio") != case["ratio"]:
            raise SystemExit(f"{case['name']}: the module has {watch.chain.settings}")
        await asyncio.sleep(SETTLE)
        if case["weak"]:
            await live.control({"set": {"obstacle": case["weak"]}})
            await asyncio.sleep(FADE)
        begin = time.monotonic() - live.start
        await asyncio.sleep(seconds)
        return live.folder, begin, begin + seconds


def gaps(times, begin, end):
    return [b - a for a, b in zip([begin, *times], [*times, end], strict=True)]


def stream(frames, begin, end):
    """Rate, age and longest gap of the frames [(t, age)] that arrived."""
    ages = sorted(age for _, age in frames if age is not None)
    return {
        "rate": len(frames) / (end - begin),
        "gap": max(gaps([t for t, _ in frames], begin, end)),
        "median": statistics.median(ages) if ages else None,
        "p95": ages[int(0.95 * len(ages))] if ages else None,
        "followed": len(ages) / len(frames) if frames else 0,
    }


def weigh(folder, begin, end):
    """What went in, what came out of the module, and what reached the goggles."""
    origins, seen = trace.Origins(), {hop: collections.defaultdict(list) for hop in ("uart", "bay", "wifi")}
    heard, sticks, packets, bad = [], 0, 0, 0
    for e in trace.read(folder / "log.jsonl"):
        t = e["t"]
        if e.get("way") == "down" and e["hop"] == "uart":
            origins.left(e["hash"], t)
        if not begin <= t < end or "hop" not in e or "ev" in e:
            continue
        if e["type"] == "sticks":
            sticks += e["n"] if e["hop"] == "uart" else 0
        elif e["way"] == "down" and e["type"] == "link" and e["hop"] == "bay":
            heard.append((e["up"], e["down"]))
        elif e["way"] == "down" and e["type"] in trace.DRONE and e["hop"] in seen and not e["drop"]:
            seen[e["hop"]][e["type"]].append((t, origins.age(e["hash"], t)))
            packets += math.ceil(e["len"] / 5) if e["hop"] == "bay" else 0
            bad += e["hop"] == "bay" and e["hash"] not in origins.seen
    out = {hop: {kind: stream(frames, begin, end) for kind, frames in kinds.items()} for hop, kinds in seen.items()}
    ups, downs = zip(*heard, strict=True)
    return {
        **out,
        "up": statistics.mean(ups),
        "down": statistics.mean(downs),
        "worst": min(downs),
        "sticks": sticks / (end - begin),
        "packets": packets / (end - begin),
        "unknown": bad,
    }


def one(name, seconds):
    """In a process of its own: prints the result as JSON."""
    case = next(c for c in CASES if c["name"] == name)
    alone, load = isolate(), os.getloadavg()[0]
    folder, begin, end = asyncio.run(fly(case, seconds, alone))
    result = weigh(folder, begin, end)
    print(json.dumps({**case, "seconds": seconds, "load": [load, os.getloadavg()[0]], "run": folder.name, "measured": result}))
    return 0


def measure(seconds, only, beside):
    """All cases, `beside` at a time. Results go to runs/measured.jsonl."""
    names = [c["name"] for c in CASES if not only or only in c["name"]]
    file = RUNS / "measured.jsonl"
    file.parent.mkdir(exist_ok=True)
    while names:
        group, names = names[:beside], names[beside:]
        going = [
            subprocess.Popen(
                [sys.executable, ROOT / "tgemu", "measure", "--case", str(name), "--seconds", str(seconds)],
                stdout=subprocess.PIPE,
                text=True,
            )
            for name in group
        ]
        for process in going:
            said = process.communicate()[0]
            if process.returncode:
                return 1
            with file.open("a") as out:
                out.write(json.dumps({**json.loads(said), "beside": len(group)}) + "\n")
            show(json.loads(said))
    return 0


def ms(seconds):
    return "   -" if seconds is None else f"{seconds * 1e3:4.0f}"


def show(r):
    m, slots = r["measured"], 500 / int(r["ratio"][2:])
    print(
        f"\n{r['name']}: heard up {m['up']:.1f} %, down {m['down']:.1f} % (worst {m['worst']}), sticks {m['sticks']:.0f}/s, "
        f"packets {m['packets']:.1f} of {slots:.1f}/s, unknown {m['unknown']}, load {r['load'][0]:.0f} {r['load'][1]:.0f}"
    )
    print("            in /s  out /s  median  95 %  gap ms  followed  goggles /s  median")
    for kind, bay in sorted(m["bay"].items()):
        end = m["wifi"].get(kind)
        print(
            f"  {kind:9s} {m['uart'][kind]['rate']:5.2f}   {bay['rate']:5.2f}    {ms(bay['median'])}  {ms(bay['p95'])}    "
            f"{ms(bay['gap'])}      {bay['followed']:4.0%}  " + (f"     {end['rate']:5.2f}    {ms(end['median'])}" if end else " not sent"),
            flush=True,
        )
