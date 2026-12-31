# SPDX-License-Identifier: AGPL-3.0-or-later
"""The kernel's input devices, one model of them for both UIs: goggles/init.py runs it inside the rig, dji/sandbox.py beside DJI's UI.

A device is a set of readers. Whoever grabbed it (EVIOCGRAB) is the only one that hears it, a release included; what a program writes
into it reaches the readers as a key does. The programs' side is goggles/ui/evdev.h. Standard library only: the rig runs it on the
system's Python.
"""

import contextlib
import errno
import mmap
import os
import pathlib
import re
import socket
import struct
import threading
import time

RIG_H = dict(re.findall(r"^#define (RIG_\w+) +(\S+)$", (pathlib.Path(__file__).parent / "ui/rig.h").read_text(), re.M))
STATE, NAME, DEVICES = int(RIG_H["RIG_STATE"]), int(RIG_H["RIG_NAME"]), int(RIG_H["RIG_DEVICES"])
HELLO, GRAB = int(RIG_H["RIG_HELLO"], 16), int(RIG_H["RIG_GRAB"], 16)
EVENT, ANSWER = struct.Struct("<qqHHi"), struct.Struct("<i")
UINPUT, STICK, FIRST = 1, 2, 3  # FIRST + n: /dev/input/event<n>
NAMES = {0: "gpio_keys", 1: "ext_touch", 2: "ext_key", 3: "omc_keys"}  # as /proc/bus/input/devices of Goggles 3 has them


class Inputs:
    def __init__(self, folder):
        """folder: what the goggles have as /dev/input."""
        self.folder = pathlib.Path(folder)
        self.lock = threading.RLock()
        self.opened = {}  # {ticket: (device, socket, does it read)}
        self.grabbed = {}  # {device: ticket}
        self.tickets = 0
        with open(self.folder / pathlib.PurePath(RIG_H["RIG_INPUT_STATE"].strip('"')).name, "w+b") as f:
            f.truncate(STATE * DEVICES)
            self.state = mmap.mmap(f.fileno(), STATE * DEVICES)
        for n, name in NAMES.items():
            self.plug(n, name)
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(self.folder / pathlib.PurePath(RIG_H["RIG_INPUT_SOCKET"].strip('"')).name))
        s.listen(64)
        threading.Thread(target=self.accept, args=(s,), daemon=True).start()

    def plug(self, n, name):
        self.state[n * STATE : (n + 1) * STATE] = name.encode().ljust(NAME, b"\0") + bytes(STATE - NAME)
        os.mknod(self.folder / f"event{n}")  # not open(): in the rig that one is ours for these names (goggles/ui/shim.c)

    def unplug(self, n):
        (self.folder / f"event{n}").unlink(missing_ok=True)
        with self.lock:
            for device, s, _ in self.opened.values():
                if device == FIRST + n:
                    with contextlib.suppress(OSError):
                        s.shutdown(socket.SHUT_RDWR)

    def accept(self, s):
        while True:
            one, _ = s.accept()
            threading.Thread(target=self.serve, args=(one,), daemon=True).start()

    def serve(self, s):
        """One open device: first who it is, then what it writes. A grab comes on a connection of its own, so that its answer does not
        lie among the events."""
        ticket = None
        try:
            _, _, kind, code, value = EVENT.unpack(s.recv(EVENT.size, socket.MSG_WAITALL))
            if kind == GRAB:
                s.sendall(ANSWER.pack(self.grab(value, code)))
                return
            if kind != HELLO:
                return
            with self.lock:
                ticket = self.tickets = self.tickets + 1
                self.opened[ticket] = (code, s, bool(value))
                s.sendall(ANSWER.pack(ticket))  # before any event
            while len(raw := s.recv(EVENT.size, socket.MSG_WAITALL)) == EVENT.size:
                self.event(FIRST + 3 if code == UINPUT else code, *EVENT.unpack(raw)[2:])
        except (OSError, struct.error):
            pass
        finally:
            with self.lock:
                device = self.opened.pop(ticket, (None,))[0]
                if ticket and self.grabbed.get(device) == ticket:
                    del self.grabbed[device]
            s.close()

    def grab(self, ticket, on):
        """The kernel's answers: 0, or why not."""
        with self.lock:
            if ticket not in self.opened:
                return errno.ENODEV
            device = self.opened[ticket][0]
            if on and device in self.grabbed:
                return errno.EBUSY
            if not on and self.grabbed.get(device) != ticket:
                return errno.EINVAL
            if on:
                self.grabbed[device] = ticket
            else:
                del self.grabbed[device]
            return 0

    def event(self, device, kind, key, value):
        """A key that does not change is no event, as in the kernel; 2 is a repeat."""
        with self.lock:
            n = device - FIRST
            if kind == 1 and n >= 0 and value != 2:
                at = n * STATE + NAME + key // 8
                if self.state[at] >> key % 8 & 1 == value:
                    return
                self.state[at] = self.state[at] & ~(1 << key % 8) | value << key % 8
            now = time.time()
            raw = EVENT.pack(int(now), int(now % 1 * 1e6), kind, key, value)
            only = self.grabbed.get(device)
            for ticket, (of, s, reads) in self.opened.items():
                if of == device and reads and only in (None, ticket):
                    with contextlib.suppress(OSError):
                        s.send(raw, socket.MSG_DONTWAIT)
