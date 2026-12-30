# SPDX-License-Identifier: AGPL-3.0-or-later
"""How much farther a setting carries: the drone goes to and fro at 300 m while its signal gets a decibel weaker every three seconds.

  python -m analog.reach [still]    all settings, three flights each, into runs/analog/reach.json (15 minutes). still: one scene all the
                                    way, so that only the signal changes: reach-still.json

The reach is where fewer than nine pictures in ten are still steady (analog/fly.py). A decibel is 12 % of distance in free space.
"""

import concurrent.futures
import json
import sys
from typing import Any

import numpy as np

from analog import fly, still
from analog.flight import clear_way, leg
from chain.paths import RUNS

STEP, HOLD, FIRST, LAST = 0.004, 3.0, 4, 33
SEEDS = (5, 6, 7)
SETTINGS = {
    "as they are": [],
    "weak_recovery on": ["weak_recovery=1"],
    "antennas: two": ["antennas=Two"],
    "antennas: best one": ["antennas=Best of 4"],
    "click_filter: single samples": ["click_filter=Single samples"],
    "click_filter off": ["click_filter=Off"],
    "channel_filter off": ["channel_filter=0"],
    "steady_black off": ["steady_black=0"],
    "sync_flywheel off": ["sync_flywheel=0"],
    "weak_picture off": ["weak_picture=0"],
    "temporal_filter off": ["temporal_filter=0"],
    "hold_lost_lines off": ["hold_lost_lines=0"],
    "bandwidth: 10 MHz": ["bandwidth=10 MHz"],
    "weak_recovery, two antennas": ["weak_recovery=1", "antennas=Two"],
    "weak_recovery, flywheel off": ["weak_recovery=1", "sync_flywheel=0"],
}


def ring():
    """To and fro on an arc at 300 m, 12 m/s, leaning as a quad does."""
    a, t = clear_way(), np.arange(0, 3 + (LAST - FIRST + 2) * HOLD, STEP)
    angle = a + 0.14 * np.sin(12 / 300 / 0.14 * t)
    place = np.array([leg(x, 300, 44) for x in angle])
    roll, pitch, yaw = 0.35 * np.sin(0.9 * t), -0.25 + 0.1 * np.sin(0.53 * t), angle + 1.2 * np.sin(0.21 * t)
    cr, sr, cp, sp, cy, sy = (f(x / 2) for x in (roll, pitch, yaw) for f in (np.cos, np.sin))
    ned = np.stack([cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy], 1)
    k = np.sqrt(0.5)  # north east down to east north up
    w, x, y, z = ned.T
    enu = np.stack([-k * (x + y), k * (w + z), k * (w - z), k * (y - x)], 1)
    np.hstack([t[:, None], place, enu]).tofile(fly.FLIGHT / "ring.bin")
    return t[-1]


def steps(folder):
    """{dB weaker: (steady, median C/N, luma)}"""
    r, steady, _ = fly.judge(folder, settled=(1, 3))
    out: Any = {}
    for i in range(LAST - FIRST + 1):
        some = (r["t"] > 3 + i * HOLD + 0.2) & (r["t"] <= 3 + (i + 1) * HOLD)
        if some.sum() > 20:
            out[FIRST + i] = (float(steady[some].mean()), float(np.median(r["cn"][some])), float(np.sqrt(np.mean(r["luma"][some] ** 2))))
    return out


def reach(tables, least=0.9):
    """The dB at which the mean over the flights falls under `least`, between two steps by a straight line."""
    db = sorted(tables[0])
    mean = [np.mean([t.get(d, (0,))[0] for t in tables]) for d in db]
    for i in range(1, len(db)):
        if mean[i] < least and all(m < least for m in mean[i : i + 2]):
            return db[i - 1] + (mean[i - 1] - least) / max(1e-9, mean[i - 1] - mean[i])
    return db[-1]


def main():
    seconds, still_scene = ring(), "still" in sys.argv
    kind, ref, top = ("still", "ring-ref-still", "ring-still") if still_scene else ("ntsc", "ring-ref", "ring")
    if still_scene:
        np.memmap(fly.FLIGHT / "fields-ntsc", still.FIELD, "r")[480:482].tofile(fly.FLIGHT / "fields-still")
    ladder = [(3 + i * HOLD, f"loss={FIRST + i}") for i in range(LAST - FIRST + 1)]
    fly.run(ref, (), fly.CLEAN, kind, keep=True, threads=5, flight="ring.bin", seconds=seconds)

    def one(name, seed):
        folder = f"{top}/{name.replace(' ', '-').replace(':', '')}-{seed}"
        return steps(
            fly.run(folder, SETTINGS[name], f"seed={seed}", flight="ring.bin", seconds=seconds, events=ladder, reference=ref, kind=kind)
        )

    with concurrent.futures.ThreadPoolExecutor(22) as pool:
        jobs = {(name, seed): pool.submit(one, name, seed) for name in SETTINGS for seed in SEEDS}
        done = {key: job.result() for key, job in jobs.items()}
    out: dict[str, Any] = {}
    for name in SETTINGS:
        tables = [done[name, seed] for seed in SEEDS]
        edge = reach(tables)
        alone = [reach([t]) for t in tables]
        cn = {d: np.mean([t[d][1] for t in tables]) for d in tables[0]}
        out[name] = {
            "db": edge,
            "each": alone,
            "cn": float(np.interp(edge, list(cn), list(cn.values()))),
            "strong_luma": float(np.mean([t[FIRST][2] for t in tables])),
            "steps": {d: float(np.mean([t[d][0] for t in tables])) for d in tables[0]},
        }
    first = out["as they are"]["db"]
    for name, o in out.items():
        gain = o["db"] - first
        print(
            f"{name:30s} {gain:+5.1f} dB  {10 ** (gain / 20) * 100 - 100:+5.0f} % distance  ends at C/N {o['cn']:4.1f}  "
            f"flights {' '.join(f'{e - first:+.1f}' for e in o['each'])}  luma error close by {o['strong_luma']:.1f}",
            flush=True,
        )
    (RUNS / f"analog/reach{'-still' if still_scene else ''}.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
