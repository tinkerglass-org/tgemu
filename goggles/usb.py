# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles' two link interfaces for a browser: web/usb.js makes a WebUSB device of them. No USB of this PC has a part in it: the ends of
core.link's endpoints are pipes in the goggles' /dev (init.py), and only the page that `./tgemu goggles` serves reaches them.
"""

import json
import os
import select
import threading
import time

FIRST = 9  # the number of the first link interface (TinkerGlass's contract/device.json, usb)
QUIET = 4.0  # s without a read: the tab that had claimed it is gone
lock = threading.Lock()
held = {}  # interface: {"who", "out", "in", "read"}


def folder(machine, number):
    return machine.path(f"/dev/usb-ffs/tgc{number - FIRST}")


def there(machine):
    """Are the goggles plugged in, in the mode that has these interfaces?"""
    mode = machine.read("/dev/props/sys.usb.state") if machine.on() else ""
    return mode.startswith("tinkerglass") and (folder(machine, FIRST) / "ep2").exists()


def drop(number):
    end = held.pop(number, None)
    for name in ("out", "in"):
        if end:
            os.close(end[name])


def claim(machine, number, who):
    """core.link waits in open() for somebody at the other end: we are."""
    with lock:
        end = held.get(number)
        if end and end["who"] != who and time.monotonic() - end["read"] < QUIET:
            return 409
        drop(number)
        if not there(machine):
            return 410
        ends = time.monotonic() + 3
        reads = os.open(folder(machine, number) / "ep2", os.O_RDONLY | os.O_NONBLOCK)
        while True:
            try:
                writes = os.open(folder(machine, number) / "ep1", os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError:  # nobody reads there: the mods do not run
                if time.monotonic() > ends:
                    os.close(reads)
                    return 410
                time.sleep(0.05)
        os.set_blocking(writes, True)
        held[number] = {"who": who, "out": writes, "in": reads, "read": time.monotonic()}
        return 200


def mine(number, who):
    end = held.get(number)
    return end if end and end["who"] == who else None


def get(handler, path):
    """/usb/state, or /usb/N/WHO: what the goggles send next, 204 when that is nothing for a while."""
    machine = handler.life.machine
    if path == "/usb/state":
        return handler.reply(200, json.dumps({"there": there(machine)}).encode(), "application/json")
    number, who = int(path.split("/")[2]), path.split("/")[3]
    ends = time.monotonic() + 2
    while time.monotonic() < ends:
        if not (end := mine(number, who)) or not there(machine):
            return handler.reply(410)
        end["read"] = time.monotonic()
        if select.select([end["in"]], [], [], 0.2)[0]:
            data = os.read(end["in"], 1 << 16)
            if data:
                return handler.reply(200, data, "application/octet-stream")
            time.sleep(0.02)  # core.link has not opened it yet, or closed it
    return handler.reply(204)


def post(handler, path, body):
    """/usb/N/WHO/claim, release or out."""
    _, _, number, who, what = path.split("/")
    number = int(number)
    if what == "claim":
        return handler.reply(claim(handler.life.machine, number, who))
    if not (end := mine(number, who)):
        return handler.reply(410)
    if what == "release":
        with lock:
            drop(number)
    else:
        try:
            view = memoryview(body)
            while view:
                view = view[os.write(end["out"], view) :]
        except OSError:
            return handler.reply(410)
    return handler.reply(200)
