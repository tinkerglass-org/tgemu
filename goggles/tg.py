# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs the platform's own `tg` against the goggles of a run, shut in so that it cannot reach any others.

It gets the goggles' network, where nothing but 127.0.0.1 is, a file system without USB's devices and without /sys, an `adb` that is ours
(adb.py) and a home of its own. `sealed` looks from the inside whether that is so, each time, and refuses else.
"""

import json
import os
import pathlib
import shutil
import subprocess

from chain.paths import ROOT, WORK
from goggles.build import PLATFORM, RIG

SEAL = r"""
set -e
mount -t tmpfs none /sys
mkdir -p /sys/class
for d in /dev/bus /run/udev; do [ -d $d ] && mount -t tmpfs none $d; done
for tty in /dev/ttyACM* /dev/ttyUSB* /dev/hidraw*; do [ -e "$tty" ] && mount --bind /dev/null "$tty"; done
[ -z "$(find /sys/bus /dev/bus -mindepth 1 2>/dev/null)" ] || { echo "not sealed: USB is in sight" >&2; exit 99; }
mine='lo'; [ "$(stat -Lc %i /proc/self/ns/net)" = "$1" ] || mine='lo|wlan0|air[0-9]*'; shift   # $1: the network that we came from
[ "$(tail -n +3 /proc/net/dev | grep -vEc "^ *($mine):")" = 0 ] ||
    { echo "not sealed: a network is in sight" >&2; exit 99; }
exec "$@"
"""


def command(machine, *words):
    """What to run, and with which environment."""
    if not machine.config.get("enter"):
        raise SystemExit(f"tg does not reach the goggles with the UI {machine.ui}: they have no USB. Use ./tgemu goggles without --ui")
    home = machine.folder / "home"
    home.mkdir(exist_ok=True)
    keep = {name: value for name, value in os.environ.items() if name in ("PATH", "LANG", "TERM", "NO_COLOR")}
    env = {
        **keep,
        "HOME": str(home),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": "/tmp",
        "ADB": str(ROOT / "goggles/adb.py"),
        "NODE_NO_WARNINGS": "1",
        "TGEMU_GOGGLES": str(machine.folder),
        "TG_VERSION_SUFFIX": "rig",
        "ANDROID_NDK_HOME": str(RIG / "ndk"),
        "NODE_COMPILE_CACHE": str(RIG / "node-cache"),
        **machine.config.get("tg", {}),  # the VM has an adb of its own
    }
    return [
        *sealed(machine.config["net"], machine.config.get("shares_net")),
        "node",
        f"{getattr(machine, 'platform', None) or machine.config.get('platform', PLATFORM)}/bin/tg.js",
        *words,
    ], env


def by_usb(machine, others=0):
    """From now on `tg` finds these goggles on USB (usb.mjs), as on a desk, and adb lists so many other devices beside them."""
    over = {"TGEMU_USB": str(machine.path("")), "NODE_OPTIONS": f"--import={ROOT / 'goggles/usb.mjs'}", "TGEMU_OTHERS": str(others)}
    machine.config["tg"] = {**machine.config.get("tg", {}), **over}


def sealed(net, shared=False):
    """How to run a program shut in with the goggles whose network namespace the process `net` has. shared: that of the run, which we are
    in already; SEAL looks whether it is one of its own."""
    into = f"nsenter -t {net} -U --preserve-credentials {'' if shared else '-n'} -- unshare -m bash -c".split()
    return [*into, SEAL, "seal", str(os.stat("/proc/self/ns/net").st_ino)]


def run(machine, *words, seconds=300):
    argv, env = command(machine, *words)
    return subprocess.run(
        argv, env=env, cwd=machine.folder, capture_output=True, text=True, timeout=seconds, check=False, stdin=subprocess.DEVNULL
    )


def begin(machine, *words):
    """Without waiting: for what happens in the middle of it. It leads a process group of its own."""
    argv, env = command(machine, *words)
    out = open(machine.folder / "tg.txt", "ab")
    return subprocess.Popen(argv, env=env, cwd=machine.folder, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)


def ask(machine, *words, seconds=300):
    """The JSON answer of a command. A failed one says why in it."""
    done = run(machine, *words, "--json", seconds=seconds)
    lines = done.stdout.strip().splitlines()
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        return {"ok": False, "error": (done.stdout + done.stderr).strip()[-800:]}


def show(machine, *words):
    argv, env = command(machine, *words)
    return subprocess.run(argv, env=env, cwd=machine.folder, check=False).returncode


def put_on(machine, folder):
    """Builds the mod in `folder` for these goggles, keeps its ZIP in work/mods for runs, and installs it."""
    if not (folder / "mod.json").exists():
        print(f"no mod.json in {folder}")
        return 1
    manifest = json.loads((folder / "mod.json").read_text())
    name = manifest["id"]
    out = WORK / "mods"
    out.mkdir(parents=True, exist_ok=True)
    platform = pathlib.Path(machine.config.get("platform", PLATFORM))
    made = platform / "out/tinkerglass-mod.zip"
    made.unlink(missing_ok=True)
    pack = ["dev", "pack", f"--dir={folder}"]
    if manifest.get("web", {}).get("panel"):
        if code := show(machine, "dev", "panel", f"--dir={folder}"):
            return code
        pack.append(f"--panel={platform / 'out/panels' / name}")
    if code := show(machine, *pack):
        return code
    shutil.move(made, out / f"{name}.zip")
    print(f"built: {out / name}.zip")
    return show(machine, "install", str(out / f"{name}.zip"), "--yes")
