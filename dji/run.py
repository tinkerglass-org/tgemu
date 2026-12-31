# SPDX-License-Identifier: AGPL-3.0-or-later
"""`./tgemu dji`: DJI's own UI on the page of ./tgemu goggles, or a picture of it, or a check without one."""

import argparse
import re
import secrets
import sys
import time

from dji import firmware, serve
from goggles.seen import DATA, Failed
from setup.manifest import Missing


def command(words):
    parser = argparse.ArgumentParser(prog="tgemu dji", description="DJI's own UI with TinkerGlass, from the firmware of your goggles.")
    parser.add_argument("port", nargs="?", type=int, default=8179, help="of the page")
    serve.options(parser)
    parser.add_argument("--copy-firmware", action="store_true", help="from the connected goggles, only reading; needs `adb` as root")
    parser.add_argument("--force", action="store_true", help="with --copy-firmware: replace the copy that is there")
    parser.add_argument("--keys", default="", help='press these once it is up: "SWIPE DOWN OK"; a number waits so many seconds')
    parser.add_argument("--shot", metavar="FILE", help="write a JPEG after the keys, and end")
    parser.add_argument("--check", action="store_true", help="does TinkerGlass start in it, and do its menus open? Exit code")
    chosen = parser.parse_args(words)
    try:
        if chosen.copy_firmware:
            return firmware.copy(chosen.force)
        firmware.found()
        more = ["--aircraft", chosen.aircraft, "--flight", "none" if chosen.check else chosen.flight, *["--fresh"] * chosen.fresh]
        more += ["--state", str(chosen.state), *(["--platform", chosen.platform] if chosen.platform else [])]
        seconds = 600 if chosen.platform else 60  # it may have to be built
        if not (chosen.check or chosen.shot or chosen.keys):
            from goggles import run

            return run.serve(chosen.port, ui="dji", more=more, seconds=seconds)
        from goggles.run import another

        with another("dji", more, seconds) as machine:
            if chosen.check:
                return check(machine)
            press(machine, chosen.keys)
            if chosen.shot:
                print(machine.snap(chosen.shot))
        return 0
    except (Missing, Failed) as error:
        print(error, file=sys.stderr)
        return 1


def press(machine, keys):
    time.sleep(3)  # the first picture is there before the first key is heard
    for name in keys.split():
        if re.fullmatch(r"[\d.]+", name):
            time.sleep(float(name))
        else:
            machine.press(name.upper(), gap=0.4)


class Console:
    """TinkerGlass's own menu, by the file in which it tells what it shows."""

    def __init__(self, machine):
        self.machine, self.token = machine, f"host-{secrets.token_hex(8)}"

    def ask(self):
        file = self.machine.path(f"{DATA}/run/ui.state.req")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"{self.token}\n")
        time.sleep(0.3)

    def says(self):
        rows = [line.split("\t") for line in self.machine.read(f"{DATA}/run/ui.state").splitlines()]
        known = {row[0]: row[1] for row in reversed(rows) if len(row) > 1}
        return known if known.get("req") == self.token and known.get("open") == "1" else {}

    def title(self):
        self.ask()
        return self.says().get("title", "")


def check(machine):
    """DJI's menu, More, tinkerglass, its Mods, one mod's page; whether every module is there; an aircraft that comes and goes."""
    console = Console(machine)
    machine.until(
        lambda: "created new UAV for" in (machine.folder / "dji.log").read_text(errors="replace"), 20, "DJI's UI to know the aircraft"
    )
    print("ok   DJI's home is up")
    press(machine, "SWIPE 1 DOWN DOWN DOWN DOWN OK 1 OK 1")
    machine.until(console.title, 10, "TinkerGlass's menu to open from DJI's")
    print("ok   TinkerGlass opens from DJI's menu")
    for _ in range(5):
        if console.title() == "Mods":
            break
        machine.press("DOWN", gap=0.4)
    if console.title() != "Mods":
        raise Failed(f"its Mods did not open, but {console.title()!r}")
    rows = [line.split("\t") for line in machine.read(f"{DATA}/run/ui.state").splitlines()]
    listed = sum(row[0] == "item" for row in rows)
    mods = [line.split()[1] for line in machine.read("/vendor/tinkerglass/current/index").splitlines() if line.startswith("mod ")]
    own = [name for name in mods if not name.startswith("core.")]
    if listed < len(own):
        raise Failed(f"{listed} of {len(own)} mods are listed")
    print(f"ok   {len(own)} mods: {', '.join(own)}")
    machine.press("RIGHT", "OK", gap=0.4)
    page = machine.until(lambda: (name := console.title()) != "Mods" and name, 5, "the page of the first mod")
    print(f"ok   the page of {page} opens")
    machine.until(machine.running, 45, "every module to start")
    print(f"ok   {machine.read(f'{DATA}/run/health').strip()}")
    aircraft(machine)
    return 0


def aircraft(machine):
    """One that connects, is armed, disarmed and gone while the UI runs. DJI's UI has to notice, and tell the Analog mod."""
    ui = machine.folder / "dji.log"
    steps = (
        ("10", "connected", lambda: ui.read_text(errors="replace"), "sdr becomes connected"),
        ("11", "armed", machine.log, "the O4 aircraft is armed"),
        ("10", "disarmed", machine.log, "the O4 aircraft is disarmed"),
        ("00", "gone", lambda: ui.read_text(errors="replace"), "modem link disconnected"),
    )
    for flight, name, log, words in steps:
        had = log().count(words)
        machine.ask(flight=flight)
        machine.until(lambda log=log, words=words, had=had: log().count(words) > had, 15, f"the aircraft to be {name}")
    print("ok   an aircraft connects, is armed, disarmed and gone, live")
