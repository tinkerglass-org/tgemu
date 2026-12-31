# SPDX-License-Identifier: AGPL-3.0-or-later
"""How much of this computer the emulated goggles' programs take, and an estimate of what they would take on the goggles.

A run measures the programs of one pair of goggles from outside: each process's CPU time, memory, threads and open files, grouped
by the mod or the platform part it belongs to, the picture updates a second, and how long a button takes to show. A short CPU
benchmark, the same one measured on the goggles (docs/goggles.md, "Performance"), turns the computer's seconds into the goggles'
seconds, so a mod's share of the goggles' four cores and its memory can be checked without the goggles.

  ./tgemu goggles perf [--seconds N] [--json] [--save FILE] [--budget FILE] [--open MOD]

The budget file has the numbers to stay under, each optional:
  {"cpu_percent": 25, "rss_kb": 524288, "updates_per_s": 1, "key_ms": 500,
   "parts": {"network": {"cpu_percent": 10, "rss_kb": 65536}}}
`cpu_percent` and each part's are percentages of one of the goggles' four cores, estimated from the benchmark. What was not
measured, or has another name, is over budget too. Memory is the most that a part's processes had together; what they share is counted
in each of them.
"""

import argparse
import contextlib
import json
import os
import pathlib
import re
import sys
import time

from chain.paths import BIN

# The benchmark on the goggles: dd of 32 MiB into sha256sum, user + sys seconds from `time`, measured 2026-12-30 on firmware
# 01.00.1600 build 38460, idle home screen with TinkerGlass. The same command here, scaled by the two, estimates the goggles' CPU time.
BENCH = "dd if=/dev/zero bs=1048576 count=32 2>/dev/null | sha256sum >/dev/null"
BENCH_SECONDS = 0.26
BENCH_COMMAND = f"time ({BENCH})"
TICKS = os.sysconf("SC_CLK_TCK")


def namespace(pid):
    """The namespaces whose members belong to one emulated device, or {} when the process is gone.
    Mount is not one of them: a booted device's init has a mount namespace of its own below its holder's."""
    out = {}
    for kind in ("user", "net"):
        try:
            out[kind] = os.readlink(f"/proc/{pid}/ns/{kind}")
        except OSError:
            return {}
    return out


def members(anchor):
    """{host pid: process} of the emulated device that anchor is in (goggles/machine.py or dji/sandbox.py)."""
    want = namespace(anchor)
    if not want:
        return {}
    found = {}
    for folder in pathlib.Path("/proc").glob("[0-9]*"):
        pid = int(folder.name)
        if pid == anchor:
            continue
        with contextlib.suppress(OSError):
            if (namespaces := namespace(pid)) and all(namespaces[kind] == want[kind] for kind in want):
                found[pid] = process(pid)
    return found


def process(pid):
    """One process of the device, as the host sees it."""
    with contextlib.suppress(OSError):
        raw = pathlib.Path(f"/proc/{pid}/stat").read_text()
        end = raw.rfind(")")
        rest = raw[end + 2 :].split()
        name = raw[raw.find("(") + 1 : end]
        utime, stime, threads = int(rest[11]), int(rest[12]), int(rest[17])
        status = pathlib.Path(f"/proc/{pid}/status").read_text()
        cmdline = pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        rss = threads_in = 0
        for line in status.splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1])
            elif line.startswith("Threads:"):
                threads_in = int(line.split()[1])
        try:
            fds = len(os.listdir(f"/proc/{pid}/fd"))
        except OSError:
            fds = 0
        return {
            "pid": pid,
            "comm": name,
            "cmd": cmdline,
            "began": int(rest[19]),
            "ticks": utime + stime,
            "rss_kb": rss,
            "threads": threads_in or threads,
            "fds": fds,
        }
    return None


def part_of(cmd):
    """Which mod or platform part a command line is, for the summary."""
    if match := re.search(r"/(?:mods|mods-external)/([^/]+)/", cmd):
        return match.group(1)
    if "/core/bin/network" in cmd:  # a mod by that name before it came into the core
        return "network"
    name = os.path.basename(cmd.split()[0]) if cmd else ""
    core = {
        "tgd": "core.tgd",
        "tg-usbd": "core.usbd",
        "tinkerglass_hub": "core.hub",
        "tinkerglass_link": "core.link",
        "tinkerglass_settings": "core.settings",
        "dji_glasses": "dji.ui",
    }
    if name in core:
        return core[name]
    if name.startswith("qemu-"):
        return "dji"
    if name.startswith("python") or name == "init":
        return "init"
    if name in ("flash", "holder"):
        return None
    return "other"


def scan(anchor):
    """{part: {pid: process}} of one device, without the emulator's own processes."""
    out: dict[str, dict[int, dict]] = {}
    for pid, one in members(anchor).items():
        if one is None:
            continue
        part = part_of(one["cmd"])
        if part is None:
            continue
        out.setdefault(part, {})[pid] = one
    return out


def calibrate(machine_shell):
    """Goggles' seconds per second of this computer's CPU, from the benchmark both run; None when it did not answer."""
    done = machine_shell(BENCH_COMMAND, seconds=60)
    user = re.search(r"user\s+(\d+)m([\d.]+)s", done.stderr)
    system = re.search(r"sys\s+(\d+)m([\d.]+)s", done.stderr)
    if not user or not system:
        return None
    took = int(user[1]) * 60 + float(user[2]) + int(system[1]) * 60 + float(system[2])
    return BENCH_SECONDS / took if took > 0 else None


def summarize(samples, took):
    """({part: numbers}, CPU seconds, most memory in kB) of the scans of `took` seconds, the first of them from its start."""
    known = {(pid, one["began"]): one["ticks"] for procs in samples[0].values() for pid, one in procs.items()}
    ticks: dict[str, int] = dict.fromkeys(samples[0], 0)
    for sample in samples[1:]:
        for part, procs in sample.items():
            ticks.setdefault(part, 0)
            for pid, one in procs.items():
                key = (pid, one["began"])  # one that started since has no ticks from before
                ticks[part] += max(0, one["ticks"] - known.get(key, 0))
                known[key] = one["ticks"]

    def most(part, what):
        return max(sum(one[what] for one in sample.get(part, {}).values()) for sample in samples)

    summary = {
        part: {
            "processes": len(samples[-1].get(part, {})),
            "cpu_s": round(ticks[part] / TICKS, 3),
            "cpu_percent": round(ticks[part] / TICKS / took * 100, 2),
            "rss_kb": most(part, "rss_kb"),
            "threads": most(part, "threads"),
            "fds": most(part, "fds"),
        }
        for part in sorted(ticks)
    }
    rss = max(sum(one["rss_kb"] for procs in sample.values() for one in procs.values()) for sample in samples)
    return summary, sum(ticks.values()) / TICKS, rss


def measure(machine, seconds=8.0, interval=0.5, open_mods=(), shell=None, keys=True):
    """Samples one running device for `seconds`. Returns a dict that `table` prints and JSON keeps."""
    anchor = machine.config.get("net")
    if not anchor:
        raise RuntimeError("the goggles have no network process to measure from")
    if open_mods:
        from goggles import tg

        for mod in open_mods:
            tg.run(machine, "dev", "open", mod)
    began = time.monotonic()
    frame_file = machine.config.get("frame")
    frames = _frame_seq(frame_file)
    samples = [scan(anchor)]
    while time.monotonic() - began < seconds:
        time.sleep(min(interval, max(0.05, seconds - (time.monotonic() - began))))
        samples.append(scan(anchor))
    took = time.monotonic() - began
    frame_updates = max(0, (_frame_seq(frame_file) - frames) // 2)
    summary, total_cpu, total_rss = summarize(samples, took)
    key_ms = _key_latency(machine) if keys else None
    result = {
        "seconds": round(took, 3),
        "parts": summary,
        "total": {"cpu_s": round(total_cpu, 3), "cpu_percent": round(total_cpu / took * 100, 2), "rss_kb": total_rss},
        "updates_per_s": round(frame_updates / took, 2) if took else 0,
        "key_ms": key_ms,
    }
    if shell is not None:
        scale = calibrate(shell)
        if scale:
            result["goggles_cpu_scale"] = round(scale, 3)
            result["goggles_total_cpu_percent"] = round(total_cpu / took * 100 * scale, 2)
            for one in summary.values():
                one["goggles_cpu_percent"] = round(one["cpu_percent"] * scale, 2)
    return result


def _frame_seq(path):
    try:
        with open(path, "rb") as f:
            return int.from_bytes(f.read(8)[4:8], "little")
    except OSError:
        return 0


def _key_latency(machine):
    """Milliseconds from pressing OK until the picture changes; None when it did not."""
    frame_file = machine.config.get("frame")
    if not frame_file or not pathlib.Path(frame_file).exists():
        return None
    before = _frame_seq(frame_file)
    began = time.monotonic()
    machine.key("OK", True)
    down = True
    while time.monotonic() < began + 1.5 and _frame_seq(frame_file) == before:
        time.sleep(0.005)
        if down and time.monotonic() > began + 0.02:
            machine.key("OK", False)
            down = False
    changed = time.monotonic()
    if down:
        machine.key("OK", False)
    if _frame_seq(frame_file) == before:
        return None
    took = (changed - began) * 1000
    with contextlib.suppress(Exception):
        time.sleep(0.15)
        machine.press("BACK", hold=0.02, gap=0.01)
    return round(took, 1)


def table(result):
    lines = [
        f"for {result['seconds']:.1f} s, {result['updates_per_s']:.1f} picture updates a second"
        + (f", OK shows in {result['key_ms']:.0f} ms" if result.get("key_ms") else "")
    ]
    scale = result.get("goggles_cpu_scale")
    lines.append(
        f"{'part':18s} {'procs':>5s} {'cpu %':>7s}" + (f" {'goggles %':>9s}" if scale else "") + f" {'rss kB':>9s} {'thr':>4s} {'fds':>4s}"
    )
    for name, one in result["parts"].items():
        extra = f" {one['goggles_cpu_percent']:9.1f}" if scale and "goggles_cpu_percent" in one else ""
        lines.append(
            f"{name:18s} {one['processes']:5d} {one['cpu_percent']:7.2f}{extra} {one['rss_kb']:9d} {one['threads']:4d} {one['fds']:4d}"
        )
    extra = f" {result['goggles_total_cpu_percent']:9.1f}" if scale and "goggles_total_cpu_percent" in result else ""
    lines.append(f"{'total':18s} {'':5s} {result['total']['cpu_percent']:7.2f}{extra} {result['total']['rss_kb']:9d}")
    if scale:
        lines.append(f"goggles CPU seconds per second here: {scale:.2f} (benchmark {BENCH_SECONDS:.2f} s on the goggles)")
    return "\n".join(lines)


def budget_failures(result, budget):
    """What in `budget` the run is over, as words; empty when it passes."""
    bad = []

    def limit(name, value, most, least=False):
        if value is None:
            bad.append(f"{name}: not measured, limit {most}")
        elif value < most if least else value > most:
            bad.append(f"{name}: {value:.1f} {'<' if least else '>'} {most}")

    def usage(name, one, limits):
        if "cpu_percent" in limits:
            limit(f"{name} cpu_percent", one["goggles_cpu_percent"], limits["cpu_percent"])
        if "rss_kb" in limits:
            limit(f"{name} rss_kb", one["rss_kb"], limits["rss_kb"])

    def unknown(name, limits, *names):
        bad.extend(f"{name}{one}: no such limit" for one in limits if one not in names)

    unknown("", budget, "cpu_percent", "rss_kb", "updates_per_s", "key_ms", "parts")
    usage("total", {"goggles_cpu_percent": result.get("goggles_total_cpu_percent"), "rss_kb": result["total"]["rss_kb"]}, budget)
    if "updates_per_s" in budget:
        limit("updates_per_s", result["updates_per_s"], budget["updates_per_s"], least=True)
    if "key_ms" in budget:
        limit("key_ms", result["key_ms"], budget["key_ms"])
    for part, limits in budget.get("parts", {}).items():
        unknown(f"{part} ", limits, "cpu_percent", "rss_kb", "required")
        one = result["parts"].get(part)
        if (not one or not one["processes"]) and limits.get("required", True):
            bad.append(f"{part}: not running")
        if one:
            usage(part, {"goggles_cpu_percent": None, **one}, limits)
    return bad


def command(words):
    from goggles import run as goggles_run
    from goggles.seen import Failed

    options = argparse.ArgumentParser(prog="tgemu goggles perf", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("--seconds", type=float, default=8.0)
    options.add_argument("--open", action="append", default=[], metavar="MOD", help="open this mod as a tap in the menu does")
    options.add_argument("--json", action="store_true", help="only the JSON")
    options.add_argument("--save", metavar="FILE", help="write the JSON there")
    options.add_argument("--budget", metavar="FILE", help="budget JSON to stay under; exit code 1 when over")
    options.add_argument("--no-calibrate", action="store_true", help="skip the benchmark, which a cpu_percent budget needs")
    chosen = options.parse_args(words)
    if not (BIN / "panel").exists():
        raise SystemExit("not built: ./tgemu setup camera")
    bundle = goggles_run.WHAT
    try:
        with goggles_run.ours() as machine:
            from goggles import tg

            tg.run(machine, "dev", "push", f"--bundle={machine.config.get('bundle', bundle)}", "--yes", seconds=200)
            machine.until(machine.running, 60, "the mods to run")
            machine.look()
            shell = None if chosen.no_calibrate else (lambda line, seconds=60: machine.sh(line, seconds=seconds))
            result = measure(machine, chosen.seconds, open_mods=chosen.open, shell=shell)
            if chosen.save:
                path = pathlib.Path(chosen.save)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(result, indent=1) + "\n")
            if chosen.json:
                print(json.dumps(result))
            else:
                print(table(result))
            bad = []
            if chosen.budget:
                bad = budget_failures(result, json.loads(pathlib.Path(chosen.budget).read_text()))
                for line in bad:
                    print(f"over budget: {line}", file=sys.stderr)
            return 1 if bad else 0
    except Failed as error:
        raise SystemExit(f"goggles perf: {error}") from None


if __name__ == "__main__":
    raise SystemExit(command(sys.argv[1:]))
