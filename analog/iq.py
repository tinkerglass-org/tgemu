# SPDX-License-Identifier: AGPL-3.0-or-later
"""A recorded receive stream (.iqp) through the Analog mod's own decoder: what is in it, and how fast it decodes.

  python -m analog.iq inspect FILE.iqp
  python -m analog.iq replay FILE.iqp [--seconds N] [--conf KEY=VALUE ...] [--budget FILE] [--json]

An .iqp file is what `iqcap` writes on the goggles (view/iq_pack.h): an `iqp_frame_hdr` and its payload frame after frame.
`replay` feeds it to analog/native/bench.c, the same decoder and view code as on the goggles (plain C here), measures the wall
and CPU time it takes and compares it with the air time in the file: a picture the goggles can show must decode faster than real
time. A budget file is JSON with optional `realtime_min` (air seconds per wall second) and `cpu_max` (percent of one core,
user + system time over wall time); replay exits 1 when over.
"""

import argparse
import json
import os
import pathlib
import resource
import struct
import subprocess
import sys
import tempfile
import time

from chain.paths import BIN

BENCH = BIN / "analog/analog_bench"
HEADER = struct.Struct("<4sHBBHHI")  # view/iq_pack.h: iqp_frame_hdr
RATE = 15_360_000  # view/radio.h: RADIO_RATE
FORMATS = {1: ("PHASE8", 1), 2: ("IQ44", 1), 3: ("PH8X2", 2), 4: ("IQ8X4", 8), 5: ("IQ8_MRC4", 2)}


def frames(path):
    """Every whole frame of an .iqp file: (header dict, payload bytes)."""
    with open(path, "rb") as stream:
        while header := stream.read(HEADER.size):
            if len(header) != HEADER.size:
                raise ValueError("incomplete IQP1 header")
            magic, seq, fmt, _shift, n, peak, lost = HEADER.unpack(header)
            kind = fmt & 0x0F
            if magic != b"IQP1" or kind not in FORMATS:
                raise ValueError(f"bad IQP1 header: {magic!r} format {kind}")
            name, stride = FORMATS[kind]
            prelude = 4 if kind == 3 else 16 if kind == 5 else 0
            size = n * stride + (prelude if n else 0)
            if size + HEADER.size > 32768:
                raise ValueError("frame exceeds RADIO_FRAME_MAX")
            payload = stream.read(size)
            if len(payload) != size:
                raise ValueError("incomplete payload")
            yield {"seq": seq, "format": name, "n": n, "lost": lost, "paused": bool(fmt & 0x80), "peak": peak}, payload


def inspect(path):
    """What an .iqp file holds: frames, samples, seconds of air, formats, and whether it is continuous."""
    counts, samples, lost, gaps, paused = {}, 0, 0, 0, 0
    expected = None
    size = 0
    for one, payload in frames(path):
        name = one["format"]
        counts[name] = counts.get(name, 0) + 1
        if expected is not None and one["seq"] != expected:
            gaps += 1
        expected = (one["seq"] + 1) & 0xFFFF
        samples += one["n"]
        lost += one["lost"]
        paused += bool(one["paused"])
        size += HEADER.size + len(payload)
    if not samples:
        raise ValueError("no samples in the file")
    return {
        "path": str(path),
        "bytes": size,
        "frames": sum(counts.values()),
        "formats": counts,
        "samples": samples,
        "seconds": round((samples + lost) / RATE, 3),
        "lost": lost,
        "pauses": paused,
        "sequence_gaps": gaps,
        "continuous": not (lost or paused or gaps),
    }


def replay(path, seconds=None, conf=(), threads=1):
    """Runs the decoder over the file, or its first `seconds`, as fast as it can; returns its time and decoded size."""
    if not BENCH.exists():
        sys.exit("not built: ./tgemu setup analog")
    if seconds is None:
        seconds = inspect(path)["seconds"] + 1  # the bench stops at the file's end, or after 1 s when it is not told
    with tempfile.TemporaryDirectory(prefix="tgemu-iq-") as name:
        folder = pathlib.Path(name)
        folder.joinpath("conf").write_text("".join(f"{line}\n" for line in conf))
        argv = [str(BENCH), "-i", str(path), "-c", folder / "conf", "-o", folder]
        argv += ["-t", str(seconds)]
        env = {**os.environ, "OMP_NUM_THREADS": str(threads), "AIR_ALONE": "1"}
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        began = time.monotonic()
        done = subprocess.run(argv, capture_output=True, text=True, env=env, check=False)
        wall = time.monotonic() - began
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
        if done.returncode:
            sys.exit(f"analog bench failed ({done.returncode}): {done.stderr[-400:]}")
        air = None
        for line in done.stderr.splitlines():
            if " s of air " in line:
                air = float(line.split(" s of air ")[0])
        output = folder / "fields.bin"
        rows = output.stat().st_size if output.exists() else 0
    if air is None:
        air = inspect(path)["seconds"]
    return {
        "air_s": round(air, 3),
        "wall_s": round(wall, 3),
        "cpu_s": round(cpu, 3),
        "realtime": round(air / wall, 2) if wall else 0,
        "cpu_percent": round(cpu / wall * 100, 1) if wall else 0,
        "rows_bytes": rows,
        "decoded": rows > 0,
    }


def budget_failures(result, budget):
    bad = []
    if "realtime_min" in budget and result["realtime"] < budget["realtime_min"]:
        bad.append(f"realtime {result['realtime']:.2f} < {budget['realtime_min']}")
    if "cpu_max" in budget and result["cpu_percent"] > budget["cpu_max"]:
        bad.append(f"cpu {result['cpu_percent']:.1f}% > {budget['cpu_max']}%")
    return bad


def command(words):
    parser = argparse.ArgumentParser(prog="python -m analog.iq", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="what", required=True)
    one = sub.add_parser("inspect")
    one.add_argument("file", type=pathlib.Path)
    one.add_argument("--json", action="store_true")
    two = sub.add_parser("replay")
    two.add_argument("file", type=pathlib.Path)
    two.add_argument("--seconds", type=float)
    two.add_argument("--conf", action="append", default=[], metavar="KEY=VALUE")
    two.add_argument("--threads", type=int, default=1)
    two.add_argument("--budget", type=pathlib.Path)
    two.add_argument("--json", action="store_true")
    chosen = parser.parse_args(words)
    try:
        info = inspect(chosen.file)
    except (OSError, ValueError) as error:
        sys.exit(f"{chosen.file}: {error}")
    if chosen.what == "inspect":
        print(json.dumps(info, indent=None if chosen.json else 1))
        return 0
    result = {**info, **replay(chosen.file, chosen.seconds, chosen.conf, chosen.threads)}
    print(json.dumps(result, indent=None if chosen.json else 1))
    bad = budget_failures(result, json.loads(chosen.budget.read_text())) if chosen.budget else []
    for line in bad:
        print(f"over budget: {line}", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(command(sys.argv[1:]))
