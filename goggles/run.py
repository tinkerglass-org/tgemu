# SPDX-License-Identifier: AGPL-3.0-or-later
"""`./tgemu goggles`: starts the goggles, puts the platform with its mods on them as `tg` does, and shows them on a page until it is
stopped.
"""

import argparse
import contextlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import Any

from chain import child
from chain.paths import BIN, ROOT, RUNS
from chain.run import answers
from goggles import head, tg
from goggles.build import RIG, VERSION
from goggles.machine import Machine, new_folder
from goggles.seen import HOLD, Failed, Seen, last

WHAT = f"{RIG}/bundle-{VERSION}.zip"


class Life:
    """The power switch, and what the goggles do by themselves: a reboot is one, a switching off is not."""

    def __init__(self, machine):
        self.machine, self.doing, self.said = machine, "", ""
        self.lock = threading.Lock()

    def power(self, how):
        with self.lock:
            on = self.machine.pid
            if how == "on" and not on:
                self.machine.boot()
            elif how == "cut" and on:
                self.machine.cut()
            elif how == "off" and on:
                self.machine.ask(prop=["sys.powerctl", "off"])

    def watch(self):
        while True:
            time.sleep(0.2)
            with self.lock, contextlib.suppress(IndexError, Failed):
                if (
                    self.machine.pid
                    and self.machine.lines.queue
                    and self.machine.lines.queue[0][0] == "down"
                    and self.machine.goes_down() == 10
                ):
                    self.machine.boot()

    def tg(self, *words):
        """One at a time, as one pair of hands would. The page shows which, and how it ended."""
        if self.doing:
            return
        self.doing, self.said = " ".join(words[:2]), ""

        def work():
            done = tg.run(self.machine, *words)
            lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
            self.said, self.doing = "" if done.returncode == 0 else lines[-1] if lines else f"tg {words[0]} failed", ""

        threading.Thread(target=work, daemon=True).start()


def flight():
    """The drone's pictures of the newest flight that is in the air, to lie behind what the goggles draw."""
    for control in sorted(RUNS.glob("2*/ctl.sock"), reverse=True):
        video = control.parent / "video"
        if video.exists() and answers(control):
            return video
    return None


# Another UI than ours: a program that makes FOLDER/goggles.json, runs until its standard input ends, and takes what it made with it.
PROGRAMS = (("pattern", "goggles/pattern.py"), ("dji", "dji/serve.py"), ("vm", "vm/serve.py"))
OTHERS: Any = {name: [sys.executable, ROOT / file] for name, file in PROGRAMS}


@contextlib.contextmanager
def another(ui, more=(), seconds=60):
    folder = new_folder(ui)
    program = OTHERS[ui]
    process = child.start([*program, *more, folder], stdin=subprocess.PIPE, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    try:
        Seen.until(lambda: (folder / "goggles.json").exists() or process.poll() is not None, seconds, f"{ui} to start")
        if process.poll() is not None:
            sys.exit(f"{ui} ended with {process.returncode}")
        machine = Seen(folder)
        yield machine
        machine.blink()
    finally:
        process.stdin.close()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()


def ours():
    video = flight()
    machine = Machine(name="platform", video=video)
    machine.boot()
    if video:
        print(f"behind it: {video.parent.name}", file=sys.stderr, flush=True)
        machine.ask(flight="10")
    return machine


def serve(port, install=True, ui="standin", more=(), seconds=60):
    from goggles import page

    if not (BIN / "panel").exists():
        sys.exit("not built: ./tgemu setup camera")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with ours() if ui == "standin" else another(ui, more, seconds) as machine:
        life = Life(machine)
        machine.look()  # from this thread: what a request's thread starts dies with it (chain/child.py)
        if "power" in machine.can:
            threading.Thread(target=life.watch, daemon=True).start()
        if install and machine.config.get("enter") and (words := machine.config.get("first", ["dev", "push", f"--bundle={WHAT}", "--yes"])):
            life.tg(*words)
        print(f"{machine.folder}\nCtrl+C ends them", flush=True)
        if machine.config.get("enter"):
            print("./tgemu goggles tg status    # `tg` for these goggles, and only these", flush=True)
        with contextlib.suppress(KeyboardInterrupt):
            page.serve(life, port)
    return 0


DRONE = {"gone": "00", "connected": "10", "armed": "11"}


def turn(machine, words):
    """YAW PITCH ROLL, swing DEGREES SECONDS [AXIS], or a file with a track."""
    options = argparse.ArgumentParser(
        prog="tgemu goggles head", description="YAW PITCH ROLL in degrees; swing DEGREES SECONDS [yaw|pitch|roll]; or FILE"
    )
    options.add_argument("how", nargs="+", help="FILE has a line for each pose: seconds yaw pitch roll")
    options.add_argument("--repeat", action="store_true", help="begin the file again when it is over, not stay at its end")
    chosen = options.parse_args(words)
    try:
        if chosen.how[0] == "swing":
            degrees, seconds, *axis = chosen.how[1:]
            what = {"track": head.swing(float(degrees), float(seconds), *axis), "repeats": True}
        elif len(chosen.how) == 3:
            what = [float(word) for word in chosen.how]
        else:
            what = {"track": head.track(pathlib.Path(chosen.how[0]).read_text()), "repeats": chosen.repeat}
    except (ValueError, TypeError, OSError) as error:
        sys.exit(f"goggles head: {error}")
    machine.ask(head=what)
    return 0


def command(words):
    """The words after `./tgemu goggles`."""
    verb, *rest = words if words and not words[0].isdigit() and not words[0].startswith("-") else ["run", *words]
    if verb == "build":
        from goggles import build

        options = argparse.ArgumentParser(prog="tgemu goggles build")
        options.add_argument("what", nargs="?", default="all", choices=("all", "source", "standins", "releases", "site", "careless"))
        options.add_argument("--from", dest="source", metavar="CHECKOUT[@COMMIT]", help="the platform's sources, with --rig NAME")
        chosen = options.parse_args(rest)
        if chosen.source and not build.NAME:
            options.error("--from needs --rig NAME: the default build stays what it is")
        return build.build(chosen.what, chosen.source)
    if verb == "tg":
        return tg.show(last(), *rest)
    if verb == "mod":
        if len(rest) != 1:
            sys.exit("goggles mod FOLDER: the one with the mod's mod.json")
        return tg.put_on(last(), pathlib.Path(rest[0]).expanduser().resolve())
    if verb == "check":
        from goggles import checks

        return checks.command(rest)
    if verb == "sound":
        from goggles import sound

        known = last()
        path = rest[0] if rest else "buzzer.wav"
        with open(path, "wb") as f:
            f.write(sound.wav(sound.notes((known.folder / "dev/buzzer").read_text())))
        print(path)
        return 0
    if verb == "run":
        options = argparse.ArgumentParser(prog="tgemu goggles")
        options.add_argument("port", nargs="?", type=int, default=8179)
        options.add_argument("--ui", choices=("standin", *OTHERS), default="standin", help="whose UI is in the goggles")
        options.add_argument("--empty", action="store_true", help="without the platform on them")
        chosen = options.parse_args(rest)
        return serve(chosen.port, not chosen.empty, chosen.ui)
    if verb == "snap":
        machine = last()
        print(machine.snap(rest[0]))
        machine.blink()
        return 0
    if verb == "key":
        options = argparse.ArgumentParser(prog="tgemu goggles key")
        options.add_argument("keys", nargs="+", metavar="KEY", help="UP, DOWN, LEFT, RIGHT, OK, BACK; TAP; SWIPE with DJI's own UI")
        options.add_argument("--hold", type=float, default=HOLD, metavar="S", help=f"seconds that each stays down (default {HOLD})")
        options.add_argument("--gap", type=float, default=0.15, metavar="S", help="seconds between them (default 0.15)")
        chosen = options.parse_args(rest)
        last().press(*(key.upper() for key in chosen.keys), hold=chosen.hold, gap=chosen.gap)
        return 0
    if verb == "head":
        return turn(last(), rest)
    if verb == "wear":
        options = argparse.ArgumentParser(prog="tgemu goggles wear", description="With DJI's own UI: put them on, or take them off.")
        options.add_argument("how", choices=("on", "off"))
        last().ask(wear=options.parse_args(rest).how == "on")
        return 0
    if verb == "drone":
        options = argparse.ArgumentParser(prog="tgemu goggles drone", description="What DJI's link tells the goggles of a drone.")
        options.add_argument("how", choices=DRONE)
        last().ask(flight=DRONE[options.parse_args(rest).how])
        return 0
    if verb == "perf":
        from goggles import perf

        return perf.command(rest)
    if verb == "validate":
        from goggles import validate

        return validate.command(rest)
    if verb == "analog":
        from goggles import analog

        return analog.command(rest)
    sys.exit(
        f"goggles: {verb}? [PORT] [--ui UI] [--empty], build, mod FOLDER, tg ..., key [--hold S] KEY..., head ..., "
        "drone ..., wear on|off, snap FILE, sound [FILE], "
        "check [NAME], perf, validate FOLDER, analog FILE.iqp"
    )


def state(life):
    """What the page shows, from the platform's own files, where the goggles have them in reach."""
    m = life.machine
    here = {"ui": m.ui, "can": m.can, "doing": life.doing, "said": life.said}
    if not m.root:
        return {
            **here,
            "mood": "stock" if m.on() else "off",
            "version": None,
            "versions": [],
            "mods": [],
            "health": "",
            "armed": False,
            "crash": "",
            "usb": "",
        }
    index = m.read("/vendor/tinkerglass/current/index").splitlines()
    session, busy = m.session(), life.doing.startswith(("dev push", "install"))
    if not m.on():
        mood = "off"
    elif session:
        mood = "healthy" if session.get("healthy") == "1" else "running" if m.running() else "starting"
    else:
        mood = "installing" if busy else "stock"
    return {
        **here,
        "mood": mood,
        "version": next((line.split()[1] for line in index if line.startswith("version ")), None),
        "versions": sorted(p.name for p in m.path("/vendor/tinkerglass").glob("v*")) if index else [],
        "mods": [line.split()[1:3] for line in index if line.startswith("mod ") and not line.split()[1].startswith("core.")],
        "health": m.read("/data/tinkerglass/run/health").strip(),
        "armed": m.path("/data/tinkerglass/state/armed").exists(),
        "crash": m.read("/data/tinkerglass/state/last_crash").strip(),
        "usb": m.read("/dev/props/sys.usb.state"),
        "flight": flown.read_text().strip() if (flown := pathlib.Path(m.config.get("flight", ""))).is_file() else "",
    }


def dumps(value):
    return json.dumps(value, separators=(",", ":")).encode()
