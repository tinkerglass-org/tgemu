#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the `adb` program (platform-tools) for `tg`. It knows one device, the goggles of the run in $TGEMU_GOGGLES, and
nothing of USB. $TGEMU_OTHERS: how many phones it lists beside them. Nothing is behind those: a command for one of them fails, and so
does one that names no device.

It enters their namespaces instead of asking a server: `shell` is their root shell, `push` and `pull` copy, `forward` opens a port of
127.0.0.1 in the network that tg runs in, which is the goggles' own (goggles/tg.py). Anything it does not know is an error, never handed
on to a real adb.
"""

import json
import os
import pathlib
import socket
import subprocess
import sys
import threading

FOLDER = pathlib.Path(os.environ["TGEMU_GOGGLES"])
SERIAL = "tgemu"
OTHERS = [f"other{n}" for n in range(int(os.environ.get("TGEMU_OTHERS", 0)))]


def goggles():
    """Are they there, with the power on?"""
    config = json.loads((FOLDER / "goggles.json").read_text())
    return config if "power" not in config.get("can", []) or (FOLDER / "pid").exists() else None


def enter(*argv):
    """By the way in that goggles.json names, which starts in their user and network namespace: tg.py put us there."""
    config = goggles() or sys.exit("adb: no devices/emulators found")
    return [*config["enter"], *argv]


def shell(words):
    line = " ".join(word for word in words if word not in ("-T", "-t", "-x"))
    argv = enter("/system/bin/sh", "-c", f"umask 000\n{line}")
    os.execvp(argv[0], argv)


def copy(source, target, back):
    """Into the goggles, or out of them. adbd makes the folders and gives /data files 0644, whatever was asked."""
    inside = source if back else target
    line = 'cat "$1"' if back else 'umask 000; mkdir -p "$(dirname "$1")" && cat > "$1" && chmod 644 "$1"'
    with open(target if back else source, "wb" if back else "rb") as f:
        done = subprocess.run(
            enter("/system/bin/sh", "-c", line, "sh", inside), check=False, stdin=None if back else f, stdout=f if back else None
        )
    if done.returncode:
        sys.exit(f"adb: error: {inside}")
    print(f"{source}: 1 file {'pulled' if back else 'pushed'}")


def relay(a, b):
    while data := a.recv(1 << 16):
        b.sendall(data)
    b.shutdown(socket.SHUT_WR)


def forward(words):
    if words[0] == "--remove":
        note = FOLDER / f"forward-{words[1].removeprefix('tcp:')}"
        if note.exists():
            os.kill(int(note.read_text()), 9)
            note.unlink()
        return
    name = words[1].removeprefix("localabstract:")
    s = socket.create_server(("127.0.0.1", int(words[0].removeprefix("tcp:"))))
    port = s.getsockname()[1]
    if pid := os.fork():
        (FOLDER / f"forward-{port}").write_text(str(pid))
        print(port)
        return
    os.setsid()
    null = os.open("/dev/null", os.O_RDWR)
    for fd in range(3):
        os.dup2(null, fd)
    goggles_are = pathlib.Path(f"/proc/{json.loads((FOLDER / 'goggles.json').read_text())['net']}")
    s.settimeout(2)
    while True:
        try:
            here, _ = s.accept()
        except TimeoutError:
            if not goggles_are.exists():  # ended, however that went: nobody will remove this
                return
            continue
        here.settimeout(None)
        there = socket.socket(socket.AF_UNIX)
        try:
            there.connect(f"\0{name}")
        except OSError:
            here.close()
            continue
        here.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for pair in ((here, there), (there, here)):
            threading.Thread(target=relay, args=pair, daemon=True).start()


def main():
    words, named = sys.argv[1:], None
    while words and words[0] in ("-s", "-t"):  # by its name, or by its number in the list
        named = words[1] if words[0] == "-s" else dict(enumerate([SERIAL, *OTHERS], 1)).get(int(words[1]), "none")
        words = words[2:]
    verb, *rest = words
    if OTHERS and verb not in ("version", "devices", "start-server", "kill-server"):
        if not named:
            sys.exit("adb: more than one device/emulator")
        if named != SERIAL:
            sys.exit(f"adb: device '{named}' is not the goggles of this run")
    if verb == "version":
        print("Android Debug Bridge, tgemu's stand-in")
    elif verb == "devices":
        print("List of devices attached")
        if goggles():
            print(f"{SERIAL}  device usb:1-1 product:e3t_zv902 device:e3t_zv902 transport_id:1")
        for n, name in enumerate(OTHERS, 2):
            print(f"{name}  device usb:1-{n} product:phone model:Phone device:phone transport_id:{n}")
    elif verb == "get-serialno":
        print(SERIAL if goggles() else "unknown")
    elif verb == "get-state":
        print("device" if goggles() else sys.exit("adb: no devices/emulators found"))
    elif verb == "wait-for-device":
        while not goggles():
            threading.Event().wait(0.2)
    elif verb in ("start-server", "kill-server"):
        pass
    elif verb == "shell":
        shell(rest)
    elif verb == "push":
        copy(rest[-2], rest[-1], False)
    elif verb == "pull":
        copy(rest[-2], rest[-1], True)
    elif verb == "forward":
        forward(rest)
    else:
        sys.exit(f"adb: {verb}: not in tgemu's stand-in")


main()
