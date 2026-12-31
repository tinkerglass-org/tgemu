# SPDX-License-Identifier: AGPL-3.0-or-later
"""`./tgemu goggles check`: faults put on goggles that run the platform's own code, many of them side by side.

./tgemu goggles check                  every case with 3 seeds, and 200 power cuts
./tgemu goggles check slow             these cases only; "cut" is the power cut, "cut.update" one scene of it
      --seeds 5-9 --cuts 60 --beside 20 --short
./tgemu goggles check cut.update@17    one again, as it was. Its folder in runs/ keeps the log
"""

import argparse
import concurrent.futures
import contextlib
import json
import os
import random
import signal
import subprocess
import sys
import time
import traceback

from chain.paths import ROOT
from goggles import cases, cuts, effects, uses
from goggles.build import CHECKED, RIG
from goggles.judge import Trial
from goggles.machine import Machine, new_folder

CASES = cases.ALL | uses.ALL | effects.ALL
IMAGES = RIG / "images"
MEASURED = IMAGES / "changes.json"
# in ./tgemu test: each of these takes less than 2 minutes
SHORT = [
    "cut.install@1",
    "cut.update@1",
    "cut.rollback@1",
    "cut.start@3",
    "crash_init@1",
    "hang_init@1",
    "clock@1",
    "fx_push@1",
    "fx_head@1",
    "vendor_full@1",
    "stalled@1",
]


def one(name, folder):
    """Runs a case here, in a process of its own. Its result is the last line."""
    kind = name.split("@")[0]
    dice = random.Random(name)
    kind, _, scene = kind.partition(".")
    how = {"image": "one", **cases.HOW.get(kind, {}), **uses.HOW.get(kind, {})}
    image = cuts.SCENES[scene][0] if scene else None if kind == "images" else how.pop("image")
    how.pop("image", None)
    if image:
        how["image"] = IMAGES / f"{image}.tar"
    began, trial = time.monotonic(), None
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with Machine(folder=folder, seed=dice.randrange(1 << 20), **how) as m:
            trial = Trial(m, dice)
            if kind == "images":
                cuts.images(trial, IMAGES)
            elif kind == "count":
                trial.note(str(cuts.count(trial, scene)))
            elif kind == "cut":
                cuts.cut(trial, scene, json.loads(MEASURED.read_text()).get(scene, 60))
            else:
                CASES[kind](trial)
            (folder / "tinkerglass.log").write_text(m.log())
    except BaseException as error:
        text = traceback.format_exc()
        (folder / "error.txt").write_text(text)
        faults = trial.faults if trial else []
        faults.append(f"broke off: {type(error).__name__}: {error}")
        trial = trial or Trial(None, dice)
        trial.faults = faults
    print(
        json.dumps(
            {"name": name, "seconds": round(time.monotonic() - began), "faults": trial.faults, "notes": trial.notes, "folder": folder.name}
        )
    )
    return 0


def run(name, top):
    folder = top / name.replace("@", "-")
    folder.mkdir()
    process = subprocess.Popen(
        ["nice", "-n", "19", sys.executable, "-m", "goggles.checks", "--one", name, folder],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, _ = process.communicate(timeout=900)
        return json.loads(out.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, IndexError, ValueError) as error:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        return {
            "name": name,
            "seconds": 900,
            "faults": [f"no result: {type(error).__name__} {process.communicate()[1][-300:]}"],
            "notes": [],
        }


def prepare(top):
    """The images and how long each scene is, once for each build of the bundles."""
    if missing := [v for v in CHECKED if not (RIG / f"bundle-{v}.zip").exists()]:
        sys.exit(f"bundles missing: {missing}: ./tgemu setup goggles")
    newest = max((RIG / f"bundle-{v}.zip").stat().st_mtime for v in CHECKED)
    if MEASURED.exists() and MEASURED.stat().st_mtime > newest:
        return
    IMAGES.mkdir(exist_ok=True)
    print("the first time: images to start from, and how many changes each scene makes", flush=True)
    made = run("images@0", top)
    if made["faults"]:
        sys.exit(f"no images: {made['faults']}")
    names = [f"count.{scene}@0" for scene in cuts.SCENES if cuts.SCENES[scene][2]]
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        counted = list(pool.map(lambda name: run(name, top), names))
    if any(result["faults"] for result in counted):
        sys.exit(f"cannot measure: {[result['faults'] for result in counted if result['faults']]}")
    changes = {result["name"][6:-2]: int(result["notes"][-1]) for result in counted}
    MEASURED.write_text(json.dumps(changes))
    print(f"changes of the flash: {changes}", flush=True)


def cut_names(n, scenes=None):
    chosen = scenes or [scene for scene in cuts.SCENES if cuts.SCENES[scene][2]]
    share = sum(cuts.SCENES[scene][2] for scene in chosen)
    return [f"cut.{scene}@{k + 1}" for scene in chosen for k in range(max(1, round(n * cuts.SCENES[scene][2] / (share or 1))))]


def names_of(asked, seeds, n):
    if not asked:
        return [f"{name}@{seed}" for name in CASES for seed in seeds] + cut_names(n)
    names = []
    for word in asked:
        if "@" in word:
            names.append(word)
        elif word.startswith("cut"):
            names += cut_names(n, [word[4:]] if "." in word else None)
        elif word in CASES:
            names += [f"{word}@{seed}" for seed in seeds]
        else:
            sys.exit(f"no such check: {word}. There are: cut {' '.join(CASES)}")
    return names


def tell(result):
    known = cases.KNOWN.get(result["name"].split("@")[0].split(".")[0])
    faults = [fault for fault in result["faults"] if not (known and known in fault)]
    word = "FAULT" if faults else "known" if result["faults"] else "ok"
    print(
        f"{word:5s} {result['name']:18s} {result['seconds']:4d} s  {'; '.join(result['faults'] or result['notes'][:1])[:300]}", flush=True
    )
    return word


def check(asked, seeds, n, beside, strict=False):
    top = new_folder("check")
    prepare(top)
    names = names_of(asked, seeds, n)
    began, words = time.monotonic(), []
    with open(top / "results.jsonl", "w", buffering=1) as f, concurrent.futures.ThreadPoolExecutor(beside) as pool:
        for future in concurrent.futures.as_completed([pool.submit(run, name, top) for name in names]):
            result = future.result()
            f.write(json.dumps(result) + "\n")
            words.append(tell(result))
    counted = ", ".join(f"{words.count(word)} {word}" for word in ("ok", "known", "FAULT"))
    print(f"{counted} in {time.monotonic() - began:.0f} s: {top}/results.jsonl")
    return 1 if "FAULT" in words or (strict and "known" in words) else 0


def command(words):
    if words[:1] == ["--one"]:
        import pathlib

        return one(words[1], pathlib.Path(words[2]))
    options = argparse.ArgumentParser(prog="tgemu goggles check", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("names", nargs="*")
    options.add_argument("--seeds", default="1-3")
    options.add_argument("--cuts", type=int, default=200)
    options.add_argument("--beside", type=int, default=20)
    options.add_argument("--strict", action="store_true", help="the faults that the platform is known to have fail too")
    options.add_argument("--short", action="store_true", help="ten of them, as ./tgemu test does")
    chosen = options.parse_args(words)
    if chosen.short:
        chosen.names = list(SHORT)
    first, _, last = chosen.seeds.partition("-")
    return check(chosen.names, range(int(first), int(last or first) + 1), chosen.cuts, chosen.beside, chosen.strict)


if __name__ == "__main__":
    sys.exit(command(sys.argv[1:]))
