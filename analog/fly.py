# SPDX-License-Identifier: AGPL-3.0-or-later
"""The same flight and the same noise, decoded with one setting and another: what the pilot sees, in numbers and pictures.

  python -m analog.fly NAME [KEY=VALUE ...] [video]     one case, by phase of the flight. Keys of the mod's analog.conf,
                                                        or air.KEY of analog/native/air.c

A line is bad when it starts more than 8 samples beside its place (6 pixels) or is drawn in a wrong row, a picture is steady when at
most one line in 25 is bad: the mod's SYNC.md counts so too. `luma` and `dots` are against the same flight without noise, through the
same decoder.
"""

import concurrent.futures
import json
import os
import subprocess
import sys

import numpy as np

from analog import still
from chain.paths import BIN, BUILD, RUNS

BENCH = BIN / "analog/analog_bench"
FLIGHT = BUILD / "analog-flight"
OUT = RUNS / "analog/fly"
CLEAN = "noise_dbm=-150 power_mw=1e7 ground=0 scatter=90"
EDGE = 8 / 976


def run(
    name,
    conf=(),
    air="",
    kind="ntsc",
    seconds=None,
    shots=(),
    reference="ref",
    events=None,
    video=False,
    keep=False,
    flight="flight.bin",
    threads=1,
):
    folder = OUT / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "conf").write_text("".join(f"{line}\n" for line in conf))
    length = seconds or json.loads((FLIGHT / "phases.json").read_text())["landing"][1]
    pal = " standard=PAL" if kind.startswith("pal") else ""
    argv = [BENCH, "-v", FLIGHT / f"fields-{kind}", "-c", folder / "conf", "-a", f"seed=5{pal} {air}", "-t", str(length), "-o", folder]
    argv += ["-p", FLIGHT / flight]
    argv += ["-s", ",".join(map(str, shots))] if shots else []
    argv += ["-R"] if keep else ["-r", OUT / reference / "ref"] if reference else []
    if events:
        (folder / "events").write_text("".join(f"{t} {what}\n" for t, what in events))
        argv += ["-e", folder / "events"]
    env = {**os.environ, "OMP_NUM_THREADS": str(threads), **({"AIR_ALONE": "1"} if threads == 1 else {})}
    if not video:
        subprocess.run(["nice", "-n", "19", *argv], check=True, stderr=subprocess.DEVNULL, env=env)
        return folder
    rate = "50" if pal else "60000/1001"
    with subprocess.Popen(["nice", "-n", "19", *argv, "-V"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env) as made:
        raw = ["-f", "rawvideo", "-pix_fmt", "nv12", "-s", "720x540", "-r", rate, "-i", "-"]
        code = ["-c:v", "libx264", "-crf", "20", "-preset", "fast", "-pix_fmt", "yuv420p"]
        subprocess.run(["ffmpeg", "-v", "error", "-y", *raw, *code, folder / "seen.mp4"], stdin=made.stdout, check=True)
    return folder


def judge(folder, settled=(2.5, 7)):
    """For each picture shown: its row, whether it is steady, the share of its lines that are bad."""
    r, at = still.rows(folder), still.lines(folder)
    if not len(r):
        return r, np.zeros(0, bool), np.zeros(0)
    every = 0.02 if r["pal"][r["t"] < settled[1]].mean() > 0.5 else 0.0166833
    good = (at["field"] > settled[0] / every) & (at["field"] < settled[1] / every)
    around = np.angle(np.mean(np.exp(2j * np.pi * at["phase"][good]))) / 2 / np.pi
    off = np.remainder(at["phase"] - around + 0.5, 1) - 0.5
    beside = np.abs(off - (np.median(off[good]) if good.any() else 0)) > EDGE
    odd = at["field"] % 2 == 1
    row = at["line"] - at["truth"]
    wrong = np.zeros(len(at), bool)
    for part in (odd, ~odd):
        usual = np.median(row[good & part]) if (good & part).any() else 0
        wrong |= part & (np.abs(row - usual) > 0.75)
    counts = at["truth"] > 16  # the picture itself, not the vertical interval
    fields = at["field"].astype(int)
    size = fields.max() + 2
    bad = np.bincount(fields[counts], (beside | wrong)[counts], size) / np.maximum(1, np.bincount(fields[counts], minlength=size))
    share = bad[np.clip(r["field"].astype(int), 0, size - 1)]
    return r, share <= 0.04, share


def lost(t, steady):
    """Seconds without a steady picture, counting only from three fields in a row."""
    total, run_of = 0, 0
    for ok in steady:
        run_of = 0 if ok else run_of + 1
        total += 0 if run_of < 3 else 3 if run_of == 3 else 1
    return total * float(np.median(np.diff(t))) if len(t) > 1 else 0.0


def numbers(r, steady, share):
    if not len(r):
        return {}
    seen = r["colour_seen"] > 3
    return {
        "steady": float(steady.mean()),
        "lost_s": lost(r["t"], steady),
        "bad_lines": float(share.mean()),
        "luma": float(np.sqrt(np.mean(r["luma"] ** 2))),
        "dots": float(np.median(r["clicks"])),
        "no_colour": float((r["colour"][seen] < 0.35).mean()) if seen.any() else 0.0,
        "cn": float(np.median(r["cn"])),
        "cn_low": float(np.percentile(r["cn"], 5)),
        "gain": float(np.median(r["gain"])),
        "clear": float(r["clear"].mean()),
    }


def by_phase(folder):
    r, steady, share = judge(folder)
    out = {}
    for name, (start, end) in json.loads((FLIGHT / "phases.json").read_text()).items():
        some = (r["t"] >= start) & (r["t"] < end)
        out[name] = numbers(r[some], steady[some], share[some])
    out["whole"] = numbers(r[r["t"] > 1.5], steady[r["t"] > 1.5], share[r["t"] > 1.5])
    return out


def table(phases):
    print(f"{'':18s} C/N mid, low   steady  sync lost  bad lines   luma   dots  no colour")
    for name, n in phases.items():
        if n:
            print(
                f"{name:18s} {n['cn']:5.1f} {n['cn_low']:6.1f}   {n['steady'] * 100:5.1f} %  {n['lost_s']:6.2f} s   "
                f"{n['bad_lines'] * 100:5.1f} %  {n['luma']:5.1f}  {n['dots']:5.0f}  {n['no_colour'] * 100:5.0f} %"
            )


def reference(name="ref", conf=(), kind="ntsc"):
    if not (OUT / name / "done").exists():
        run(name, conf, CLEAN, kind, keep=True, threads=5)
        (OUT / name / "done").touch()


def many(cases, workers=20):
    """cases: {name: arguments of run()}. {name: by_phase}"""
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        jobs = {name: pool.submit(lambda n=name, a=args: by_phase(run(n, **a))) for name, args in cases.items()}
        return {name: job.result() for name, job in jobs.items()}


def main():
    name, *words = sys.argv[1:]
    video = "video" in words
    words = [w for w in words if w != "video"]
    reference()
    air = " ".join(w[4:] for w in words if w.startswith("air."))
    table(by_phase(run(name, [w for w in words if not w.startswith("air.")], air, video=video, threads=5)))


if __name__ == "__main__":
    main()
