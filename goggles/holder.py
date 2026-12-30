# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles as a thing: their flash and what is wired to them, which stay when the power goes. `python -m goggles.holder FOLDER JSON`.

It makes a root of its own in new user, mount and network namespaces: /vendor, /data and /cache are served by flash.c while the power is
on, /dev is a folder that the page can see, and there is no USB, no /sys of the PC and no network but 127.0.0.1. Then it does what it
reads on standard input: "boot SECONDS" (of uptime), "cut" (every process of the goggles killed at once, and what was not yet on the
flash is lost), "count" and "arm N" (flash.c), "end". It says "up PID", "down CODE".
"""

import contextlib
import ctypes
import fcntl
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import Any

from chain.paths import ROOT

libc = ctypes.CDLL(None, use_errno=True)
MS_RDONLY, MS_NOSUID, MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 1, 2, 32, 4096, 16384, 1 << 18
MNT_DETACH = 2
PARTS = ("vendor", "data", "cache")


def mount(source, target, kind=None, flags=0, data=None):
    args = [a if a is None else str(a).encode() for a in (source, target, kind)]
    if libc.mount(*args, flags, data and data.encode()):
        raise OSError(ctypes.get_errno(), f"mount {source} {target}: {os.strerror(ctypes.get_errno())}")


def bind(source, target, read_only=True):
    target = pathlib.Path(target)
    target.mkdir(parents=True, exist_ok=True) if pathlib.Path(source).is_dir() else (
        target.parent.mkdir(parents=True, exist_ok=True),
        target.touch(),
    )
    mount(source, target, None, MS_BIND | MS_REC)
    if read_only:
        with contextlib.suppress(OSError):  # one with flags that a user may not lift stays as it is; its files are not ours to write anyway
            mount(None, target, None, MS_BIND | MS_REMOUNT | MS_RDONLY)


def be_root(new_net):
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS | (os.CLONE_NEWNET if new_net else 0))
    for name, text in (("setgroups", "deny"), ("uid_map", f"0 {uid} 1"), ("gid_map", f"0 {gid} 1")):
        pathlib.Path(f"/proc/self/{name}").write_text(text)
    mount(None, "/", None, MS_REC | MS_PRIVATE)


def loopback():
    import socket
    import struct

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        fcntl.ioctl(s, 0x8914, struct.pack("16sh14x", b"lo", 1))


def make_root(root, dev, how):
    """The file systems. Sizes: what the goggles have free on /vendor (about 84 MB) and enough on the others."""
    mount("tmpfs", root, "tmpfs", 0, "mode=755")
    for name in ("proc", "tmp", "system", "opt/rig", "blackbox/system", "etc", "sys"):
        (root / name).mkdir(parents=True)
    for name in ("bin", "sbin", "lib", "lib64"):
        os.symlink(f"usr/{name}", root / name)
    bind("/usr", root / "usr")
    bind(how["system"], root / "system")
    bind(ROOT / "goggles", root / "opt/rig")
    for name in ("ld.so.cache", "alternatives"):
        if os.path.exists(f"/etc/{name}"):
            bind(f"/etc/{name}", root / "etc" / name)
    (root / "etc/ld.so.preload").write_text("/system/lib64/libshim.so /system/lib64/libnochown.so\n")
    (root / "etc/passwd").write_text("root:x:0:0::/data:/system/bin/sh\n")
    (root / "etc/group").write_text("root:x:0:\n")
    os.symlink("/usr/share/zoneinfo/UTC", root / "etc/localtime")
    kept(root).mkdir()
    mount("tmpfs", kept(root), "tmpfs", 0, "mode=755")
    if how.get("image"):
        subprocess.run(["tar", "--xattrs", "--xattrs-include=*", "-C", kept(root), "-xpf", how["image"]], check=True)
    for name in PARTS:
        (root / name).mkdir()
        (kept(root) / name).mkdir(mode=0o771, exist_ok=True)
        mount(kept(root) / name, root / name, None, MS_BIND)
    for name in ("vendor/etc", "vendor/firmware", "data/misc/wifi", "data/dji", "data/local/tmp", "cache/upgrade_test"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "vendor/firmware/wifi_board_ww.ini").write_text("# the card's table for the world: ours is a cable\n")
    mount("tmpfs", root / "tmp", "tmpfs", 0, "size=512m,mode=1777")
    if how.get("video"):
        (dev / "video").touch()
    bind(dev, root / "dev", read_only=False)
    if how.get("video"):  # what DJI's decoder hands out: goggles/ui/mdc.c
        mount(how["video"], root / "dev/video", None, MS_BIND)


def kept(root):
    """What the flash has while the power is off. Not in the goggles' sight."""
    return root.parent / "flash"


class Flash:
    """The program that serves the flash while the power is on."""

    def __init__(self, root, how, turn):
        self.root = root
        sizes = [arg for name in PARTS for arg in (root / name, kept(root) / name, str(how.get(f"{name}_mb", 32)))]
        for name in PARTS:
            libc.umount2(str(root / name).encode(), MNT_DETACH)
        self.program: Any = subprocess.Popen(
            [how["flash"], str(how.get("seed", 0) * 1000 + turn), *sizes],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
            env={**os.environ, "FLASH_CLOCK": str(root / "dev/clock_shift")},
        )
        self.ready = self.hear()[0]

    def hear(self):
        return self.program.stdout.readline().split() or ["gone", "0"]

    def say(self, line):
        with contextlib.suppress(OSError):
            self.program.stdin.write(f"{line}\n")

    def over(self):
        """After it ended: the kept folders lie where it was."""
        self.program.wait()
        for name in PARTS:
            libc.umount2(str(self.root / name).encode(), MNT_DETACH)
            mount(kept(self.root) / name, self.root / name, None, MS_BIND)


def devices(dev):
    """The few of the PC's that every program needs."""
    for name in ("null", "zero", "full", "random", "urandom", "tty"):
        (dev / name).touch()
        mount(f"/dev/{name}", dev / name, None, MS_BIND)
    for name in ("pts", "shm"):
        (dev / name).mkdir(exist_ok=True)
    mount("devpts", dev / "pts", "devpts", 0, "newinstance,ptmxmode=0666,mode=620")
    mount("tmpfs", dev / "shm", "tmpfs", 0, "size=64m")
    os.symlink("pts/ptmx", dev / "ptmx")
    os.symlink("/proc/self/fd", dev / "fd")


def power_on(root, uptime, how):
    """A child alone in new process, mount and time namespaces, with init as its number 1. Its process id here, and a pipe it dies with."""
    said, tell = os.pipe()
    tied, tie = os.pipe()
    first = os.fork()
    if first:
        os.close(tell), os.close(tied)
        with os.fdopen(said) as f:
            pid = int(f.read() or 0)
        os.waitpid(first, 0)
        return pid, tie
    os.close(said), os.close(tie)
    flags = os.CLONE_NEWPID | os.CLONE_NEWNS | os.CLONE_NEWUTS
    os.unshare(flags | (os.CLONE_NEWTIME if uptime is not None else 0))
    if uptime is not None:
        pathlib.Path("/proc/self/timens_offsets").write_text(
            "".join(
                f"{name} {int(uptime - time.clock_gettime(which))} 0\n"
                for name, which in (("monotonic", time.CLOCK_MONOTONIC), ("boottime", time.CLOCK_BOOTTIME))
            )
        )
    pid = os.fork()
    if pid:
        os.write(tell, str(pid).encode())
        os._exit(0)
    os.close(tell)
    os.setsid()
    mount("proc", root / "proc", "proc", MS_NOSUID)  # while the PC's is still in sight: the kernel asks for that
    os.chdir(root)
    libc.pivot_root(b".", b".")
    libc.umount2(b".", MNT_DETACH)
    os.chdir("/")
    out = os.open("/dev/init.txt", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    null = os.open("/dev/null", os.O_RDONLY)
    os.dup2(null, 0), os.dup2(out, 1), os.dup2(out, 2)
    os.dup2(tied, 3)
    os.closerange(4, 256)
    os.execve("/usr/bin/python3", ["init", "/opt/rig/init.py", str(how.get("trigger_after", 2.0))], {"PATH": "/system/bin:/usr/bin:/bin"})


def main():
    folder, how = pathlib.Path(sys.argv[1]), json.loads(sys.argv[2])
    dev = pathlib.Path(how["dev"])
    libc.prctl(1, signal.SIGKILL)
    libc.prctl(36, 1)  # what init leaves behind comes to us
    be_root(how["alone"])
    if how["alone"]:
        loopback()
    root = folder / "root"
    root.mkdir(exist_ok=True)
    make_root(root, dev, how)
    devices(root / "dev")
    running: dict[str, Any] = {"pid": 0, "tie": None, "flash": None, "turn": 0}

    def say(text):
        print(text, flush=True)

    def watch(flash, pid):
        """The flash's lines go on to machine.py. When it ends by itself, which is the cut that "arm" asked for, all else ends too."""
        while (line := flash.hear())[0] != "gone":
            say(" ".join(line))
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)

    def wait(flash, pid, watcher):
        _, status = os.waitpid(pid, 0)
        flash.say("off")  # an orderly end; after a cut it is gone already
        watcher.join()
        flash.over()
        running["pid"] = 0
        say(f"down {os.waitstatus_to_exitcode(status)}")

    say(f"made {os.getpid()}")
    for line in sys.stdin:
        verb, *rest = line.split()
        if verb == "boot" and not running["pid"]:
            for old in ("up", "init.txt"):
                (dev / old).unlink(missing_ok=True)
            for name in ("socket", "input", "props", "usb-ffs"):  # the display's files go once panel.c sees that nobody has them
                for one in sorted((dev / name).rglob("*"), reverse=True) if (dev / name).exists() else []:
                    one.rmdir() if one.is_dir() and not one.is_symlink() else one.unlink()
            if running["tie"]:
                os.close(running["tie"])
            running["turn"] += 1
            flash = running["flash"] = Flash(root, how, running["turn"])
            if flash.ready != "ready":
                sys.exit("the flash did not start")
            running["pid"], running["tie"] = pid, _ = power_on(root, float(rest[0]) if rest and rest[0] != "-" else None, how)
            say(f"up {pid}")
            watcher = threading.Thread(target=watch, args=(flash, pid), daemon=True)
            watcher.start()
            threading.Thread(target=wait, args=(flash, pid, watcher), daemon=True).start()
        elif verb in ("cut", "count", "arm") and running["pid"]:
            flash.say(line.strip())
        elif verb == "end":
            break
    if running["pid"]:
        os.kill(running["pid"], signal.SIGKILL)
        time.sleep(0.1)


if __name__ == "__main__":
    main()
