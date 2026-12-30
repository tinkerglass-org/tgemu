# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validates one mod on emulated goggles without the real ones: build it, install it, run it, exercise its settings, measure it.

  ./tgemu goggles validate FOLDER [--seconds N] [--settings N] [--budget FILE] [--json]

It starts a pair of goggles, installs the platform, builds and installs the mod (a folder with mod.json), waits until the platform
says every module is there and the UI draws, then checks: its row is in the index; its page opens; each declared setting (at most
--settings, all by default) takes an alternate value and is restored with the mod still running; its log is readable; the
performance probe measures the running goggles and fails the optional budget file; and a stop and start brings the mod back.
Each failure is a line with FAULT; a mod that passes prints every check as ok and exits 0.
"""

import argparse
import json
import pathlib

from goggles import perf, tg
from goggles.run import WHAT
from goggles.seen import DATA, VENDOR, Failed


def load(folder):
    file = folder / "mod.json"
    if not file.exists():
        raise SystemExit(f"no mod.json in {folder}")
    return json.loads(file.read_text())


def value_text(what, value):
    if what.get("type") == "bool":
        return "on" if value else "off"
    return str(value)


def alternate(what, current):
    kind = what.get("type")
    if kind == "bool":
        return "off" if current in ("on", "true", "1", "yes") else "on"
    if kind == "enum":
        options = [one["value"] if isinstance(one, dict) else one for one in what.get("options", [])]
        for one in options:
            if str(one) != str(current):
                return str(one)
        return str(current)
    if kind == "int":
        step = int(what.get("step", 1) or 1)
        low, high = int(what["min"]), int(what["max"])
        here = int(current) if str(current).lstrip("-").isdigit() else int(what.get("default", low))
        other = min(high, here + step)
        if other == here:
            other = max(low, here - step)
        return str(other)
    return None


def current_setting(machine, mod, key, default):
    text = machine.read(f"{DATA}/config/{mod}.conf")
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name.strip() == key:
            return value.strip()
    return default


def check(report, true, what):
    if true:
        report["ok"].append(what)
    else:
        report["faults"].append(what)
    return true


def validate(machine, folder, seconds, settings_limit, budget, report):
    mod = load(folder)
    mid, name = mod["id"], mod.get("name", mod["id"])
    report["mod"] = mid
    if not check(report, tg.put_on(machine, folder) == 0, "builds and installs"):
        return
    machine.until(machine.running, 90, "the mods after the install")
    machine.until(machine.healthy, 60, "a healthy session after the install")
    index = machine.read(f"{VENDOR}/current/index")
    check(report, f"mod {mid} " in index, f"{mid} is in the index")
    version = next((line.split()[1] for line in index.splitlines() if line.startswith("version ")), None)
    report["version"] = version

    config = mod.get("config", {})
    keys = list(config)[: settings_limit or None]
    report["settings"] = {}
    for key in keys:
        what = config[key]
        default = value_text(what, what.get("default"))
        was = current_setting(machine, mid, key, default)
        other = alternate(what, was)
        if other is None:
            report["settings"][key] = "skipped (no value chosen)"
            continue
        done = tg.run(machine, "config", mid, f"{key}={other}", seconds=90)
        accepted = done.returncode == 0 and machine.until(machine.running, 60, f"{mid} {key}={other} to keep running")
        if not check(report, accepted, f"setting {key}={other} accepted and the mods run"):
            report["settings"][key] = "rejected"
            continue
        check(report, current_setting(machine, mid, key, default) == other, f"setting {key}={other} is stored")
        restored = tg.run(machine, "config", mid, f"{key}={was}", seconds=90)
        okay = restored.returncode == 0 and machine.until(machine.running, 60, f"{mid} {key}={was} restored")
        okay = okay and current_setting(machine, mid, key, default) == was
        check(report, okay, f"setting {key} restored to {was}")
        report["settings"][key] = f"{was} -> {other} -> {was}" if okay else f"{was} -> {other}, not restored"

    page = tg.run(machine, "ui", "go", f"Mods/{name}", seconds=60)
    check(report, page.returncode == 0, f"its page Mods/{name} opens")
    tg.run(machine, "ui", "close", seconds=30)
    logs = tg.run(machine, "logs", f"--mod={mid}", "--lines=5", seconds=60)
    check(report, logs.returncode == 0, "its log can be read")

    result = perf.measure(machine, seconds, shell=lambda line, seconds=60: machine.sh(line, seconds=seconds))
    report["performance"] = result
    report["ok"].append(f"performance measured: {result['total']['cpu_percent']:.1f} % of one core, {result['total']['rss_kb']} kB RSS")
    if budget:
        bad = perf.budget_failures(result, budget)
        for line in bad:
            report["faults"].append(f"over budget: {line}")

    stop = tg.run(machine, "stop", seconds=90)
    stopped = stop.returncode == 0 and machine.until(lambda: not machine.session(), 40, "the mods to stop")
    check(report, stopped, "stops cleanly")
    start = tg.run(machine, "start", seconds=90)
    back = start.returncode == 0 and machine.until(machine.healthy, 90, "the mods to come back after a start")
    check(report, back, "starts again healthy after a stop")
    check(report, f"mod {mid} " in machine.read(f"{VENDOR}/current/index"), f"{mid} is still installed after a restart")


def command(words):
    from goggles import run as goggles_run

    parser = argparse.ArgumentParser(
        prog="tgemu goggles validate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("folder", type=pathlib.Path, help="the mod's folder, with mod.json")
    parser.add_argument("--seconds", type=float, default=5.0)
    parser.add_argument("--settings", type=int, default=0, help="at most this many declared settings (default: all)")
    parser.add_argument("--budget", type=pathlib.Path)
    parser.add_argument("--json", action="store_true")
    chosen = parser.parse_args(words)
    folder = chosen.folder.expanduser().resolve()
    if not (folder / "mod.json").exists():
        raise SystemExit(f"no mod.json in {folder}")
    limit = json.loads(chosen.budget.read_text()) if chosen.budget else None
    report = {"ok": [], "faults": [], "mod": None}
    try:
        with goggles_run.ours() as machine:
            tg.run(machine, "dev", "push", f"--bundle={machine.config.get('bundle', WHAT)}", "--yes", seconds=200)
            machine.until(machine.running, 60, "the platform to run")
            validate(machine, folder, chosen.seconds, chosen.settings, limit, report)
    except Failed as error:
        report["faults"].append(str(error))
    if not chosen.json:
        for line in report["ok"]:
            print(f"ok     {line}")
        for line in report["faults"]:
            print(f"FAULT  {line}")
    print(json.dumps(report) if chosen.json else f"{len(report['ok'])} ok, {len(report['faults'])} faults: {report['mod']}")
    return 1 if report["faults"] else 0
