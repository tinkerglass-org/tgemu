# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu test: scenario checks, part tests, the goggles' faults, side by side."""

import concurrent.futures
import dataclasses
import os
import subprocess
import sys
import time

from chain.paths import ROOT, WORK
from chain.run import load, needs
from setup import recipes

LIMIT = 900  # s for one of them
SKIPPED = 77  # the exit code of a test that finds that it cannot judge here


@dataclasses.dataclass
class Task:
    name: str
    argv: list
    needs: tuple = ()  # parts that have to be built
    lacks: str = ""  # why it cannot run here


# what each test needs besides the scenario checks: setup's names
NEEDS = {
    "analog": ("camera", "analog"),
    "analog_goggles": ("goggles", "analog"),
    "analog_iq": ("camera", "analog"),
    "apps_hotspot": ("apps",),
    "apps_network": ("apps",),
    "apps_pcdisplay": ("apps",),
    "apps_pcdisplay_shown": ("apps",),
    "apps_pcdisplay_wifi": ("apps",),
    "apps_phones": ("apps",),
    "apps_screencast": ("apps",),
    "betaflight": ("betaflight",),
    "betaflight_late": ("betaflight",),
    "board": ("board",),
    "camera": ("camera",),
    "display": ("apps",),
    "flight": ("betaflight",),
    "perf": ("goggles",),
    "radio": ("edgetx", "elrs"),
    "validate": ("goggles",),
}


def tasks():
    tgemu = [sys.executable, str(ROOT / "tgemu")]
    out = []
    for path in sorted((ROOT / "scenarios").glob("*.toml")):
        out.append(Task(f"check {path.stem}", [*tgemu, "check", path.stem], needs(load(path.stem, check=False))))
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        name = path.stem.removeprefix("test_")
        out.append(Task(f"test {name}", [sys.executable, "-m", f"tests.{path.stem}"], NEEDS.get(name, ())))
    out.append(Task("goggles faults", [*tgemu, "goggles", "check", "--short"], ("goggles",)))
    for name in ("flash", "seal", "seam", "app"):
        out.append(Task(f"goggles {name}", [sys.executable, "-m", f"tests.goggles_{name}"], ("goggles", "browser")))
    out.append(Task("dji", [*tgemu, "dji", "--check"], ("dji",)))
    out.append(Task("vm", [*tgemu, "vm", "--check"], ("vm",)))
    for task in out:
        lacks = [name for name in task.needs if not recipes.built(name)]
        task.lacks = f"without {', '.join(lacks)}" if lacks else ""
    return out


def last_line(text):
    line = next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")
    return line if len(line) <= 120 else line[:117] + "..."


def run_one(task):
    began = time.monotonic()
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    try:
        done = subprocess.run(
            ["nice", "-n", "19", *task.argv], cwd=ROOT, capture_output=True, text=True, timeout=LIMIT, check=False, env=env
        )
        code, text = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired as error:
        code, text = (
            124,
            "".join(part.decode(errors="replace") for part in (error.stdout, error.stderr) if part) + f"\nnot done in {LIMIT} s",
        )
    return code, time.monotonic() - began, text


def run(only, listed, beside):
    if not (WORK / "replay/example.npz").exists():
        subprocess.run([sys.executable, ROOT / "tgemu", "replay", "example"], check=True, stdout=subprocess.DEVNULL)
    every = [task for task in tasks() if not only or any(word in task.name for word in only)]
    todo, out = [t for t in every if not t.lacks], [t for t in every if t.lacks]
    for task in out:
        print(f"skip {task.name:28s} {task.lacks}")
    if listed:
        for task in todo:
            print(f"     {task.name}")
        return 0
    if not todo:
        print("nothing to test here: ./tgemu setup")
        return 1
    failed = skipped = 0
    with concurrent.futures.ThreadPoolExecutor(beside or min(6, max(1, len(os.sched_getaffinity(0)) // 4))) as pool:
        futures = {pool.submit(run_one, task): task for task in todo}
        for future in concurrent.futures.as_completed(futures):
            code, took, text = future.result()
            if code == SKIPPED:
                skipped += 1
                print(f"skip {futures[future].name:28s} {took:5.1f} s  {last_line(text)}", flush=True)
                continue
            failed += code != 0
            print(f"{'FAIL' if code else 'ok  '} {futures[future].name:28s} {took:5.1f} s  {last_line(text)}", flush=True)
            for line in [line for line in text.splitlines()[-12:] if line.strip()] if code else []:
                print(f"     | {line.strip()}", flush=True)
    print(f"{len(todo) - failed - skipped} of {len(todo)} ok, {failed} failed, {len(out) + skipped} skipped")
    return 1 if failed else 0
