# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Analog mod's own viewer behind the made-up air: does a picture come out, in its place, with colour, near and at the edge of range?

tests/test_analog.py            all is well, and each deliberate fault is caught (about 20 s)
tests/test_analog.py --break    only the first fault, as if it were the code: has to fail
"""

import concurrent.futures
import hashlib
import pathlib
import subprocess
import sys
import tempfile

import numpy as np

from analog import fly, still

STEADY = "ground=0 scatter=90 power_mw=25 seed=3"
SECONDS = 1.8
WEAK = f"{STEADY} loss=41"  # 4 dB over the noise in 10 MHz
CASES = {  # settings of the mod, the air, whether it is PAL, luma error at most
    "close by": ([], STEADY, False, 6),
    "PAL": ([], f"{STEADY} standard=PAL", True, 6),
    "two antennas": (["antennas=Two"], f"{STEADY} loss=24", False, 9),
    "combined on the goggles": (["cp_offload=0"], f"{STEADY} loss=24", False, 9),
    "edge of range, weak_recovery": (["weak_recovery=1"], WEAK, False, 26),
}
BREAKS = {
    "deviation a quarter": ([], f"{STEADY} deviation=0.25", False, 5),
    "no colour burst": ([], f"{STEADY} burst=0", False, 6),
    "transmitter 7 MHz off": ([], f"{STEADY} error_khz=7000", False, 6),
    "edge of range without weak_recovery": (["weak_recovery=0"], WEAK, False, 26),
}


def one(folder, name, case):
    conf, air, pal, most = case
    out = folder / name.replace(" ", "-").replace(",", "")
    out.mkdir()
    (out / "conf").write_text("".join(f"{c}\n" for c in conf))
    clean = folder / ("clean-pal" if pal else "clean") / "ref"
    argv = [
        fly.BENCH,
        "-v",
        folder / ("pal" if pal else "ntsc"),
        "-c",
        out / "conf",
        "-a",
        air,
        "-t",
        str(SECONDS),
        "-r",
        clean,
        "-o",
        out,
    ]
    subprocess.run(argv, check=True, stderr=subprocess.DEVNULL, env={"AIR_ALONE": "1", "OMP_NUM_THREADS": "1"})
    r, steady, _ = fly.judge(out, settled=(0.9, SECONDS))
    late = r["t"] > 0.9
    if late.sum() < 40:
        return [f"{late.sum()} pictures"], out
    seen = {
        "steady": steady[late].mean(),
        "luma": np.sqrt(np.mean(r["luma"][late] ** 2)),
        "colour": np.median(r["colour"][late]),
        "pal": r["pal"][late].mean(),
        "on time": r["on_time"][late].mean(),
    }
    wrong = [
        text
        for text, bad in (
            (f"steady {seen['steady']:.2f}", seen["steady"] < 0.95),
            (f"luma {seen['luma']:.1f}", seen["luma"] > most),
            (f"colour {seen['colour']:.2f}", seen["colour"] < 0.5),
            ("standard", seen["pal"] != pal),
            (f"on time {seen['on time']:.0f}", seen["on time"] < 85),
        )
        if bad
    ]
    return wrong, out


def clean(folder, name, pal):
    argv = [
        fly.BENCH,
        "-v",
        folder / name,
        "-a",
        f"{fly.CLEAN}{' standard=PAL' if pal else ''}",
        "-t",
        str(SECONDS),
        "-R",
        "-o",
        folder / ("clean-pal" if pal else "clean"),
    ]
    subprocess.run(argv, check=True, stderr=subprocess.DEVNULL, env={"AIR_ALONE": "1", "OMP_NUM_THREADS": "1"})


def main():
    if not (fly.BENCH).exists():
        sys.exit("not built: ./tgemu setup analog")
    failed = 0
    with tempfile.TemporaryDirectory() as name, concurrent.futures.ThreadPoolExecutor(6) as pool:
        folder = pathlib.Path(name)
        still.fields(still.card()).tofile(folder / "ntsc")
        still.fields(still.card(), True).tofile(folder / "pal")
        list(pool.map(lambda pal: clean(folder, "pal" if pal else "ntsc", pal), (False, True)))
        cases = dict([next(iter(BREAKS.items()))]) if "--break" in sys.argv else CASES
        jobs = {what: pool.submit(one, folder, what, case) for what, case in cases.items()}
        breaks = {} if "--break" in sys.argv else {what: pool.submit(one, folder, what, case) for what, case in BREAKS.items()}
        again = pool.submit(one, folder, "close by again", CASES["close by"])
        for what, job in jobs.items():
            wrong, _ = job.result()
            failed += bool(wrong)
            print(f"{'FAIL' if wrong else 'ok  '} {what:36s} {', '.join(wrong)}")
        for what, job in breaks.items():
            wrong, _ = job.result()
            failed += not wrong
            print(f"{'ok  ' if wrong else 'FAIL'} caught: {what:28s} {', '.join(wrong)}")
        if "close by" in jobs:
            same = (
                len({hashlib.sha1((out / "fields.bin").read_bytes()).digest() for out in (jobs["close by"].result()[1], again.result()[1])})
                == 1
            )
            failed += not same
            print(f"{'ok  ' if same else 'FAIL'} the same again, bit by bit")
    print("FAILED" if failed else "all good")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
