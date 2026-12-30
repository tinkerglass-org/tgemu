# SPDX-License-Identifier: AGPL-3.0-or-later
"""The VM as goggles/run.py starts another UI: writes FOLDER/goggles.json once there is a picture and ADB, and runs until its input ends."""

import json
import os
import pathlib
import signal
import sys
import threading

from goggles.seen import Failed
from setup.manifest import Missing
from vm import mods
from vm.machine import Machine


def keep(outside, ended):
    while not ended.wait(2):
        outside.look()


def serve(folder, fresh):
    ended = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: ended.set())
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a Ctrl+C is for all: who started this ends it
    threading.Thread(target=lambda: (sys.stdin.read(), ended.set()), daemon=True).start()
    machine, shown = Machine(folder, fresh), False
    outside = mods.Outside(machine)
    try:
        machine.start()
        env = machine.connect()
        os.mkfifo(machine.dev / "keys")
        threading.Thread(target=machine.listen, args=(machine.dev / "keys",), daemon=True).start()
        while not ended.wait(0.2):
            if machine.qemu.poll() is not None:
                print(f"the VM ended with {machine.qemu.returncode}: see {folder}/qemu.txt and console.log", file=sys.stderr)
                return 1
            if not shown and machine.drawn() and machine.reached() and outside.look():
                about = {
                    "ui": "vm",
                    "frame": str(machine.dev / "shared"),
                    "keys": str(machine.dev / "keys"),
                    "net": machine.qemu.pid,
                    "root": str(outside.top),
                    "can": [],
                    "private": True,
                }
                if mods.bundle():
                    about |= mods.way_in(env) | {"first": outside.first()}
                new = folder / "goggles.json.new"
                new.write_text(json.dumps(about))
                new.replace(folder / "goggles.json")
                shown = True
                threading.Thread(target=keep, args=(outside, ended), daemon=True).start()
        return 0
    finally:
        machine.end()


def main():
    *words, folder = sys.argv[1:]
    os.chdir(pathlib.Path(__file__).resolve().parent.parent)
    try:
        return serve(pathlib.Path(folder), "--fresh" in words)
    except (Missing, Failed) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
