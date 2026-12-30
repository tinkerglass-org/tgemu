# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs the Analog mod in emulated goggles on a recorded receive stream or the made-up 5.8 GHz air, through its own menu and viewer.

  ./tgemu goggles analog FILE.iqp [--seconds N] [--snap FILE] [--budget FILE] [--json]
  ./tgemu goggles analog --air [--air-set KEY=VALUE ...] [--seconds N] [--snap FILE] [--budget FILE] [--json]

A capture is put where the x86 Analog mod's service looks for one (data/analog/capture.iqp, patches/analog-x86.patch).
With --air there is none: the x86 radio (analog/native/radio_emu.c) feeds the mod's own viewer, scanner and audience from
analog/native/air.c, and data/analog/air sets the transmitter (tx_mhz default 5658, channel R1). The stock UI is driven as a
user would: Menu, Aircraft, down to ANALOG, OK; the mod opens its channel list, a channel is picked, its service starts the
mod's own analog_view, and the picture must reach state=viewing, sync=100. The performance probe measures the goggles while
it plays, and an optional budget file is checked as with `goggles perf`. In --air mode the measurement includes the simulated
radio and air; a capture replay measures the mod's decoder alone.
"""

import argparse
import json
import pathlib
import subprocess
import time
from typing import Any

from goggles import perf, tg
from goggles.run import WHAT
from goggles.seen import Failed

CAPTURE_IN = "/data/tinkerglass/data/analog/capture.iqp"
ANALOG_DIR = "/data/tinkerglass/data/analog"
STATUS = f"{ANALOG_DIR}/analog.status"
CMD = f"{ANALOG_DIR}/analog.cmd"
SERVICE_LOG = "/data/tinkerglass/run/analog/service.log"
SCAN = f"{ANALOG_DIR}/scan-results.txt"


def parse_status(text):
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def write_in(machine, data, inside):
    parent = pathlib.Path(inside).parent
    argv = machine.enter("/system/bin/sh", "-c", f"umask 000; mkdir -p {parent} 2>/dev/null; cat > {inside}")
    done = subprocess.run(argv, input=data, capture_output=True, timeout=120, check=False)
    if done.returncode != 0:
        raise Failed(f"could not write {inside} in the goggles: {done.stderr.decode(errors='replace')[-200:]}")


def copy_in(machine, local, inside):
    with open(local, "rb") as source:
        write_in(machine, source.read(), inside)


def choose_analog(machine):
    machine.press("OK", hold=0.08, gap=0.2)
    time.sleep(0.4)
    machine.press("OK", hold=0.08, gap=0.2)
    time.sleep(0.4)
    for _ in range(14):
        machine.press("DOWN", hold=0.05, gap=0.07)
    time.sleep(0.2)
    marker = len(machine.log())
    machine.press("OK", hold=0.08, gap=0.2)
    machine.until(
        lambda: "mods/analog/bin/channels" in machine.log()[marker:] and "popup in front" in machine.log()[marker:],
        10,
        "the Analog channel list to open",
    )
    time.sleep(0.6)
    machine.press("OK", hold=0.08, gap=0.2)
    machine.until(
        lambda: "locked " in machine.log()[marker:],
        5,
        "a channel to be picked",
    )


def wait_picture(machine, timeout=30):
    end = time.monotonic() + timeout
    last = {}
    while time.monotonic() < end:
        last = parse_status(machine.read(STATUS))
        if last.get("state") == "viewing" and last.get("video") == "1" and last.get("sync") == "100":
            return last
        time.sleep(0.1)
    raise Failed(f"the analog picture did not start: {last or 'no status'}")


AIR_IN = "/data/tinkerglass/data/analog/air"


def search(machine, report):
    write_in(machine, b"search common\n", CMD)
    machine.until(lambda: parse_status(machine.read(STATUS)).get("state") == "searched", 30, "the search to finish")
    hits = []
    for line in machine.read(SCAN).splitlines():
        fields = line.split()
        if len(fields) == 7 and not line.startswith("#") and fields[-1] == "1":
            hits.append(f"{fields[0]}{fields[1]} {fields[2]} MHz")
    if not hits:
        report["faults"].append("search: no channel with video in scan-results.txt")
    else:
        report["ok"].append(f"search: found {', '.join(hits)}")
    # tune back to R1 (5658 MHz), as a pick from the list does, and wait for the picture again
    write_in(machine, b"set-mode analog band R ch 1 freq 5658\n", CMD)
    status = wait_picture(machine)
    report["ok"].append(f"tuned back: state={status.get('state')}, sync={status.get('sync')}, channel={status.get('channel')}")


def audience(machine, report):
    write_in(machine, b"audience start\n", CMD)
    machine.until(lambda: parse_status(machine.read(STATUS)).get("state") == "audience", 10, "the audience to start")
    status_file = "/data/tinkerglass/run/analog/audience.status"

    def live():
        for line in machine.read(status_file).splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 6 and fields[4] == "live":
                return line
        return None

    line = machine.until(live, 20, "a live tile in the Audience")
    report["ok"].append(f"audience: {line.strip()}")
    write_in(machine, b"audience stop\n", CMD)
    status = wait_picture(machine)
    report["ok"].append(f"audience back: state={status.get('state')}, sync={status.get('sync')}, channel={status.get('channel')}")


def air_troubles(machine):
    """What the simulated radio said (analog/native/radio_emu.c): the settings it does not know, and how often it fell behind real time."""
    said = [line.partition("air: ")[2] for line in machine.read(SERVICE_LOG).splitlines() if "air: " in line]
    return sorted({line for line in said if line.startswith("no setting")}), sum("ms late" in line for line in said)


def play(machine, capture, air_set, seconds, snapshot, budget, report, run_search=False, run_audience=False):
    report["capture"] = str(capture) if capture else None
    machine.sh(f"rm -f {CAPTURE_IN} {AIR_IN}")
    if capture:
        copy_in(machine, capture, CAPTURE_IN)
    else:
        lines = ["tx_mhz=5658", "ground=0", "scatter=90", "noise_dbm=-97", "power_mw=25", "seed=3", *air_set]
        write_in(machine, "".join(f"{line}\n" for line in lines).encode(), AIR_IN)
        report["air"] = lines
    choose_analog(machine)
    status = wait_picture(machine)
    report["status"] = status
    report["ok"].append(f"picture: state={status.get('state')}, sync={status.get('sync')}, channel={status.get('channel')}")
    machine.look()
    if snapshot:
        snapshot = pathlib.Path(snapshot)
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        machine.snap(snapshot)
        report["snapshot"] = str(snapshot)
        report["ok"].append(f"snapshot written: {snapshot}")
    result = perf.measure(machine, seconds, keys=False, shell=lambda line, seconds=60: machine.sh(line, seconds=seconds))
    report["performance"] = result
    analog_part = result["parts"].get("analog")
    if analog_part:
        report["ok"].append(
            f"performance: analog {analog_part['cpu_percent']:.1f} % of a core, {analog_part['rss_kb']} kB RSS; "
            f"{result['updates_per_s']:.1f} picture updates/s"
        )
    else:
        report["faults"].append("analog: not running during the measurement")
    if not capture:
        unknown, report["air_late"] = air_troubles(machine)
        report["faults"] += [f"air: {line}" for line in unknown]
    if budget:
        for line in perf.budget_failures(result, budget):
            report["faults"].append(f"over budget: {line}")
    if run_search:
        search(machine, report)
    if run_audience:
        audience(machine, report)


def command(words):
    from goggles import run as goggles_run

    parser = argparse.ArgumentParser(prog="tgemu goggles analog", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("capture", nargs="?", type=pathlib.Path, help="an .iqp recording to replay")
    parser.add_argument("--air", action="store_true", help="simulate the 5.8 GHz air instead of replaying a capture")
    parser.add_argument(
        "--air-set", action="append", default=[], metavar="KEY=VALUE", help="with --air: change a setting of analog/native/air.c"
    )
    parser.add_argument("--search", action="store_true", help="with --air: run the mod's band search and tune back")
    parser.add_argument("--audience", action="store_true", help="with --air: open the Audience, wait for a live tile, stop it")
    parser.add_argument("--seconds", type=float, default=4.0, help="how long to measure the playing goggles")
    parser.add_argument("--snap", metavar="FILE", help="write a JPEG of the goggles while the picture plays")
    parser.add_argument("--budget", type=pathlib.Path)
    parser.add_argument("--json", action="store_true")
    chosen = parser.parse_args(words)
    if bool(chosen.capture) == bool(chosen.air):
        parser.error("name an .iqp capture or --air")
    capture = chosen.capture.expanduser().resolve() if chosen.capture else None
    if capture and not capture.is_file():
        raise SystemExit(f"no such capture: {capture}")
    if (chosen.air_set or chosen.search or chosen.audience) and not chosen.air:
        parser.error("--air-set, --search and --audience need --air")
    if wrong := [line for line in chosen.air_set if not all(line.partition("="))]:
        parser.error(f"--air-set needs KEY=VALUE, not {', '.join(wrong)}")
    budget = json.loads(chosen.budget.read_text()) if chosen.budget else None
    report: dict[str, Any] = {"ok": [], "faults": [], "capture": None, "status": {}}
    try:
        with goggles_run.ours() as machine:
            tg.run(machine, "dev", "push", f"--bundle={machine.config.get('bundle', WHAT)}", "--yes", seconds=200)
            machine.until(machine.running, 60, "the mods to run")
            machine.until(machine.healthy, 90, "a healthy session")
            play(machine, capture, chosen.air_set, chosen.seconds, chosen.snap, budget, report, chosen.search, chosen.audience)
    except Failed as error:
        report["faults"].append(str(error))
    if chosen.json:
        print(json.dumps(report))
    else:
        for line in report["ok"]:
            print(f"ok     {line}")
        for line in report["faults"]:
            print(f"FAULT  {line}")
        if report.get("air_late", 0) > 2:  # it does so once or twice as it starts
            print(
                f"note   the air fell behind real time {report['air_late']} times: this PC is too slow or busy, the rates below are too low"
            )
        if report.get("performance"):
            print(perf.table(report["performance"]))
        print(f"{len(report['ok'])} ok, {len(report['faults'])} faults")
    return 1 if report["faults"] else 0
