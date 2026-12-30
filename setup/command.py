# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu setup: from a fresh clone to a first run.

It looks for the tools it needs, fetches every source at the version that sources.toml names, builds, and ends with a check of the whole
chain. All of it goes into work/ (or where local.toml says). It never asks for root: what your distribution has to give, it names. Run it
again at any time: what is there and up to date is left alone, and what broke off goes on.
"""

import argparse
import os
import pathlib
import shutil
import subprocess
import sys
import time

from chain.paths import ROOT, TOOLS, WORK
from setup import fetch, recipes, system
from setup.manifest import Missing

VENV = ROOT / ".venv"


def command(words):
    options = argparse.ArgumentParser(prog="tgemu setup", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    every = "\n".join(f"  {name:13s}{part.why}{'  (optional)' if name in recipes.OPTIONAL else ''}" for name, part in recipes.ALL.items())
    options.epilog = f"parts:\n{every}"
    options.add_argument(
        "parts", nargs="*", metavar="PART", help="only these; else all that are not optional, and the optional ones you have"
    )
    options.add_argument("--check", action="store_true", help="only say what is there and what is missing")
    options.add_argument("--no-run", action="store_true", help="without the check of the chain at the end")
    options.add_argument("--again", action="store_true", help="build even what is up to date")
    options.add_argument("--hooks", action=argparse.BooleanOptionalAction, help="install the pre-commit hooks without asking, or never")
    chosen = options.parse_args(words)
    if unknown := [name for name in chosen.parts if name not in recipes.ALL]:
        options.error(f"no part {unknown[0]}: {', '.join(recipes.ALL)}")
    try:
        return look(chosen) if chosen.check else work(chosen)
    except Missing as error:
        print(f"\n{error}", file=sys.stderr)
    except subprocess.CalledProcessError as error:
        print(f"\nthis failed: {' '.join(map(str, error.cmd))}\nWhat was built stays; ./tgemu setup goes on from here.", file=sys.stderr)
    return 1


def wanted(chosen):
    """The parts to build, those that others need first."""
    names = chosen.parts or [
        *recipes.PARTS,
        *(name for name in recipes.OPTIONAL if recipes.available(name) and (recipes.built(name) or not recipes.ALL[name].asked)),
    ]
    order = []
    for name in names:
        order += [one for one in (*recipes.ALL[name].needs, name) if one not in order]
    return order


def packages(names):
    """What the distribution has to give for these parts, and does not yet."""
    needed = dict(system.NEEDED)
    for name in names:
        needed |= recipes.ALL[name].needed
    return system.missing(needed)


def look(chosen):
    names, bad = wanted(chosen), 0

    def say(good, what, more=""):
        nonlocal bad
        bad += not good
        print(f"{'ok     ' if good else 'MISSING'} {what}{f': {more}' if more else ''}")

    lacks = packages(names)
    say(not lacks, "packages", system.how_to_install(lacks) if lacks else "")
    refused = system.refused()
    say(not refused, "what this computer allows", refused or "")
    say(VENV.exists(), "Python packages (.venv)")
    say((TOOLS / "node").exists(), "Node")
    for name in recipes.ALL:
        if not recipes.available(name):
            print(f"-       {name}: optional, and not published yet")
        elif name in names:
            say(recipes.current(name), name, "" if recipes.current(name) else "to be built")
        else:
            print(f"-       {name}: optional, not asked for")
    print(f"in {WORK}" if WORK.exists() else f"will be in {WORK}")
    return 1 if bad else 0


def python():
    """The Python packages of uv.lock into .venv, with the computer's uv or the pinned one. True: it had to change something."""
    uv = shutil.which("uv") or fetch.unpacked("uv") / "uv"
    before = (VENV / "pyvenv.cfg").exists()
    subprocess.run([uv, "sync", "-q", "--frozen", "--project", ROOT], check=True, env={**os.environ, "VIRTUAL_ENV": ""})
    return not before


def work(chosen):
    names = wanted(chosen)
    if lacks := packages(names):
        raise Missing(f"Some packages are missing. Install them and start again:\n\n    {system.how_to_install(lacks)}")
    if refused := system.refused():
        raise Missing(refused)
    python()
    if pathlib.Path(sys.prefix) != VENV:  # from here on with the packages
        os.execv(VENV / "bin/python", [VENV / "bin/python", ROOT / "tgemu", "setup", *sys.argv[2:]])
    fetch.unpacked("node")
    ffmpeg()
    for name in names:
        if recipes.current(name) and not chosen.again:
            print(f"ok      {name}")
            continue
        began = time.monotonic()
        print(f"\n---- {name}: {recipes.ALL[name].why}", flush=True)
        recipes.make(name)
        print(f"ok      {name}, {time.monotonic() - began:.0f} s", flush=True)
    hooks(chosen.hooks)
    if chosen.no_run or chosen.parts:
        return 0
    print("\n---- the first run: a flight through every link, then each link cut in turn", flush=True)
    code = subprocess.run([sys.executable, ROOT / "tgemu", "check"], check=False).returncode
    if not code:
        print("\nBuilt. ./tgemu run starts all three devices; ./tgemu --help lists the commands.")
    return code


def ffmpeg():
    """The one that comes as a Python package has an H.264 encoder, which not every distribution's has."""
    import imageio_ffmpeg

    fetch.link("ffmpeg", imageio_ffmpeg.get_ffmpeg_exe())


def hooks(answer):
    """The checks before each commit (.pre-commit-config.yaml), for those who will change something."""
    git = ROOT / ".git"
    if answer is False or not git.is_dir() or (git / "hooks/pre-commit").exists():
        return
    if answer is None:
        if not sys.stdin.isatty():
            return
        answer = input("Will you change this project? Then the pre-commit hooks can check each commit. Install them? [y/N] ").lower() == "y"
    if answer:
        subprocess.run([VENV / "bin/prek", "install"], cwd=ROOT, check=True)
