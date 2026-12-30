# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs the Analog mod in emulated goggles on a recorded receive stream, through the mod's own menu and viewer.

  ./tgemu goggles analog FILE.iqp [--seconds N] [--snap FILE] [--budget FILE] [--json]

The capture is put where the x86 Analog mod's service looks for one (data/analog/capture.iqp, patches/analog-x86.patch).
The stock UI is driven as a user would: Menu, Aircraft, down to ANALOG, OK; the mod opens its channel list, a channel is
picked, its service starts the mod's own analog_view with -r FILE.iqp, and the picture must reach state=viewing, sync=100.
The performance probe measures the goggles while it plays, and an optional budget file is checked as with `goggles perf`.
"""

import argparse
import json
import pathlib
import subprocess
import time

from goggles import perf, tg
from goggles.run import WHAT
from goggles.seen import Failed

CAPTURE_IN = "/data/tinkerglass/data/analog/capture.iqp"
STATUS = "/data/tinkerglass/data/analog/analog.status"


def parse_status(text):
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


def copy_in(machine, local, inside):
    parent = pathlib.Path(inside).parent
    argv = machine.enter("/system/bin/sh", "-c", f"umask 000; mkdir -p {parent} 2>/dev/null; cat > {inside}")
    with open(local, "rb") as source:
        done = subprocess.run(argv, stdin=source, capture_output=True, timeout=120, check=False)
    if done.returncode != 0:
        raise Failed(f"could not copy {local} into the goggles: {done.stderr.decode(errors='replace')[-200:]}")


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


def play(machine, capture, seconds, snapshot, budget, report):
    report["capture"] = str(capture)
    copy_in(machine, capture, CAPTURE_IN)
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
    if budget:
        for line in perf.budget_failures(result, budget):
            report["faults"].append(f"over budget: {line}")


def command(words):
    from goggles import run as goggles_run

    parser = argparse.ArgumentParser(prog="tgemu goggles analog", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("capture", type=pathlib.Path, help="an .iqp recording to replay")
    parser.add_argument("--seconds", type=float, default=4.0, help="how long to measure the playing goggles")
    parser.add_argument("--snap", metavar="FILE", help="write a JPEG of the goggles while the picture plays")
    parser.add_argument("--budget", type=pathlib.Path)
    parser.add_argument("--json", action="store_true")
    chosen = parser.parse_args(words)
    capture = chosen.capture.expanduser().resolve()
    if not capture.is_file():
        raise SystemExit(f"no such capture: {capture}")
    budget = json.loads(chosen.budget.read_text()) if chosen.budget else None
    report = {"ok": [], "faults": [], "capture": None, "status": {}}
    try:
        with goggles_run.ours() as machine:
            tg.run(machine, "dev", "push", f"--bundle={machine.config.get('bundle', WHAT)}", "--yes", seconds=200)
            machine.until(machine.running, 60, "the mods to run")
            machine.until(machine.healthy, 90, "a healthy session")
            play(machine, capture, chosen.seconds, chosen.snap, budget, report)
    except Failed as error:
        report["faults"].append(str(error))
    if chosen.json:
        print(json.dumps(report))
    else:
        for line in report["ok"]:
            print(f"ok     {line}")
        for line in report["faults"]:
            print(f"FAULT  {line}")
        if report.get("performance"):
            print(perf.table(report["performance"]))
        print(f"{len(report['ok'])} ok, {len(report['faults'])} faults")
    return 1 if report["faults"] else 0
