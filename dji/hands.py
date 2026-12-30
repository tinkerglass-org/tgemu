# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fingers on DJI's UI, whether it runs in the sandbox (dji/sandbox.py) or in the VM (vm/machine.py), and what they set at first."""

import contextlib
import os
import sqlite3
import time

KEYS = {"BACK": 158, "OK": 28, "UP": 108, "DOWN": 103, "LEFT": 106, "RIGHT": 105}  # TinkerGlass's contract/device.json, as the UI gets them
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3


class Hands:
    def event(self, kind, code, value):
        """One event of Linux's input devices, to the UI."""
        raise NotImplementedError

    def key(self, name, down):
        self.event(EV_KEY, KEYS[name], int(down))

    def swipe(self):
        """A finger over the touch pad from front to back, which opens DJI's menu."""
        x, y, finger = 53, 54, 57
        for code, value in ((47, 0), (finger, 1), (x, 100), (y, 540), (48, 5), (58, 200)):
            self.event(EV_ABS, code, value)
        self.event(EV_SYN, 0, 0)
        for step in range(1, 9):
            self.event(EV_ABS, x, 100 + 1700 * step // 8)
            self.event(EV_ABS, y, 540)
            self.event(EV_SYN, 0, 0)
            time.sleep(0.025)
        self.event(EV_ABS, finger, -1)
        self.event(EV_SYN, 0, 0)

    def listen(self, pipe):
        """Does what goggles/seen.py writes into the pipe, for ever."""
        with os.fdopen(os.open(pipe, os.O_RDWR)) as lines:
            for line in lines:
                name, _, down = line.strip().partition(" ")
                if name == "SWIPE" and down != "0":
                    self.swipe()
                elif name in KEYS:
                    self.key(name, down == "1")


def first_settings(data):
    """What the first pages of new goggles write into /data: English, and the tour is over."""
    if (data / "us.db").exists():
        return
    with contextlib.closing(sqlite3.connect(data / "us.db")) as known, known:
        known.execute("create table user_settings_kv(name text primary key, value integer)")
        known.executemany("insert into user_settings_kv values (?, ?)", (("language", 2), ("novice_guidance", 1)))
