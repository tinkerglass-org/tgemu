# SPDX-License-Identifier: AGPL-3.0-or-later
"""`./tgemu vm`: the goggles' whole firmware on the page of ./tgemu goggles, or a picture of it, or a check without one."""

import argparse
import sys
import time

from dji.run import press
from goggles import tg
from goggles.seen import Failed, Seen
from setup.manifest import Missing
from vm import firmware

START = 300  # s until the first picture, also on a busy PC


def command(words):
    parser = argparse.ArgumentParser(prog="tgemu vm", description="The whole firmware of your goggles in a virtual machine.")
    parser.add_argument("port", nargs="?", type=int, default=8179, help="of the page")
    parser.add_argument("--fresh", action="store_true", help="with empty /data, and the /vendor of the firmware")
    parser.add_argument("--empty", action="store_true", help="without installing or starting TinkerGlass")
    parser.add_argument("--copy-firmware", action="store_true", help="from the connected goggles, only reading; needs `adb` as root")
    parser.add_argument("--force", action="store_true", help="with --copy-firmware: replace the copy that is there")
    parser.add_argument("--keys", default="", help='press these once it is up: "SWIPE DOWN OK"; a number waits so many seconds')
    parser.add_argument("--shot", metavar="FILE", help="write a JPEG after the keys, and end")
    parser.add_argument("--check", action="store_true", help="does it start, with TinkerGlass, and hear a button? Exit code")
    chosen = parser.parse_args(words)
    try:
        if chosen.copy_firmware:
            return firmware.copy(chosen.force)
        firmware.found()
        more = ["--fresh"] * chosen.fresh
        if not (chosen.check or chosen.shot or chosen.keys):
            from goggles import run

            return run.serve(chosen.port, not chosen.empty, ui="vm", more=more, seconds=START)
        from goggles.run import another

        with another("vm", more, START) as machine:
            if not chosen.empty:
                mods(machine)
            if chosen.check:
                return check(machine)
            press(machine, chosen.keys)
            if chosen.shot:
                print(machine.snap(chosen.shot))
        return 0
    except (Missing, Failed) as error:
        print(error, file=sys.stderr)
        return 1


def mods(machine):
    """TinkerGlass in it, by `tg`."""
    if not machine.config.get("enter"):
        print("without TinkerGlass, which ./tgemu setup dji builds")
        return
    if words := machine.config["first"]:
        done = tg.run(machine, *words, seconds=START)
        if done.returncode:
            raise Failed(f"tg {words[0]} failed: {(done.stdout + done.stderr).strip()[-800:]}")
    Seen.until(machine.running, START, "every module of TinkerGlass")
    print("ok   TinkerGlass runs, with every module")


def still(machine, seconds=5, most=60):
    """The picture, once it has stayed the same so long: the home loads its background after the first one."""
    last, since = machine.picture(20), time.monotonic()
    end = since + most
    while time.monotonic() - since < seconds:
        if time.monotonic() > end:
            raise Failed(f"the picture did not stand still for {seconds} s within {most} s")
        if (now := machine.picture(20)) != last:
            last, since = now, time.monotonic()
    return last


def check(machine):
    """Each button has to change a picture that stands still without one."""
    before = still(machine)
    print("ok   DJI's UI draws")
    for name, what in (("SWIPE", "the finger that opens DJI's menu"), ("DOWN", "the joystick"), ("BACK", "the button")):
        for _ in range(3):  # a busy PC can be late to hear one
            machine.press(name)
            now = still(machine)
            if now != before:
                break
        else:
            raise Failed(f"nothing changed after {name}")
        print(f"ok   it hears {what}")
        before = now
    return 0
