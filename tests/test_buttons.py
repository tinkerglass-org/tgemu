# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles' input devices (goggles/inputs.py, goggles/ui/evdev.h) against what Linux's evdev does: a grab between press and release,
a release that a program writes, the keys that are down. The programs' side is the rig's shim, under Python."""

import errno
import fcntl
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile

from chain.paths import ROOT

EVENT = struct.Struct("<qqHHi")
UP, KEY = 108, 1
GRAB, NAME, KEYS = 0x40044590, 0x80504506, 0x80604518  # EVIOCGRAB, EVIOCGNAME(80), EVIOCGKEY(96)


def opened(how=os.O_RDONLY, n=3):
    return os.open(f"/dev/input/event{n}", how | os.O_NONBLOCK)


def push(fd, value):
    os.write(fd, EVENT.pack(0, 0, KEY, UP, value))


def heard(fd):
    """The values of Up that this reader got: 1 pressed, 0 let go."""
    out = []
    os.set_blocking(fd, False)
    while True:
        try:
            _, _, kind, key, value = EVENT.unpack(os.read(fd, EVENT.size))
        except BlockingIOError:
            return out
        if (kind, key) == (KEY, UP):
            out.append(value)


def settle(stick):
    """What was written to the server is out: it takes one connection's events in their order, and a name shows only after them."""
    probe = opened()
    os.write(stick, EVENT.pack(0, 0, 4, 4, 1))
    os.set_blocking(probe, True)
    os.read(probe, EVENT.size)
    os.close(probe)


def refused(fd, on):
    try:
        fcntl.ioctl(fd, GRAB, on)
    except OSError as error:
        return error.errno
    return 0


def down(fd):
    return fcntl.ioctl(fd, KEYS, bytes(96))[UP // 8] >> UP % 8 & 1


def programs():
    """Under the shim."""
    stick, ui, popup = opened(os.O_WRONLY), opened(), opened()
    names = [fcntl.ioctl(opened(n=n), NAME, bytes(80)).partition(b"\0")[0].decode() for n in range(4)]
    assert names == ["gpio_keys", "ext_touch", "ext_key", "omc_keys"], names

    push(stick, 1)
    settle(stick)
    assert heard(ui) == [1] and heard(popup) == [1], "a press reaches every reader"
    assert refused(popup, 1) == 0 and refused(ui, 1) == errno.EBUSY and refused(ui, 0) == errno.EINVAL
    push(stick, 0)
    while down(stick):
        pass
    assert heard(ui) == [], "the release went past the grab"
    os.close(popup)
    while refused(ui, 1):  # a grab ends with its program
        pass
    assert refused(ui, 0) == 0

    popup = opened()
    push(stick, 1)
    settle(stick)
    assert heard(ui) == [1] and down(ui)
    own = opened(os.O_WRONLY)
    push(own, 0)  # what a popup does before it takes the buttons
    while down(stick):
        pass
    settle(stick)
    assert refused(popup, 1) == 0
    push(stick, 0)  # the finger, later: no event any more
    assert heard(ui) == [0], "the written release did not reach the other reader"
    assert heard(popup) in ([1, 0], []), "a release came twice"
    assert refused(popup, 0) == 0

    push(stick, 1)
    settle(stick)
    assert down(ui) and heard(ui) == [], "the events that wait go when the state is asked for"
    push(stick, 0)


def main():
    if sys.argv[1:] == ["programs"]:
        return programs()
    if sys.argv[1:2] == ["devices"]:
        from goggles.inputs import Inputs

        subprocess.run(["mount", "--bind", sys.argv[2], "/dev/input"], check=True)
        Inputs("/dev/input")
        env = {**os.environ, "LD_PRELOAD": sys.argv[3]}
        return subprocess.run([sys.executable, "-m", "tests.test_buttons", "programs"], env=env, timeout=30, check=False).returncode
    if not pathlib.Path("/dev/input").is_dir():
        print("skipped: no /dev/input to put ours on")
        return 0
    with tempfile.TemporaryDirectory(prefix="tgemu-buttons-") as folder:
        shim = pathlib.Path(folder) / "shim.so"
        words = [shutil.which("cc") or "cc", "-D_GNU_SOURCE", "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-o", shim]
        subprocess.run([*words, ROOT / "goggles/ui/shim.c", "-ldl"], check=True)
        (devices := pathlib.Path(folder) / "input").mkdir()
        inside = ["unshare", "--user", "--map-root-user", "--mount", sys.executable, "-m", "tests.test_buttons", "devices", devices, shim]
        code = subprocess.run(inside, cwd=ROOT, check=False).returncode
    print("FAILED" if code else "all good")
    return code


if __name__ == "__main__":
    sys.exit(main())
