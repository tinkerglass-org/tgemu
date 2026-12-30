# SPDX-License-Identifier: AGPL-3.0-or-later
"""DJI's whole firmware in a virtual machine: QEMU's generic ARM board, Google's kernel for virtual Android devices, and from /init on
DJI's own programs, each started by DJI's own init.

The partition `system` is only read. The others are copies, which stay as the last run left them. Its screen is a piece of memory
that both sides see (ivshmem), laid out as goggles/ui/rig.h says.
"""

import contextlib
import fcntl
import mmap
import os
import pathlib
import shutil
import struct
import subprocess
import tempfile
from typing import Any

from chain import child
from chain.paths import WORK
from dji.hands import Hands, first_settings
from goggles.seen import Seen, memory
from goggles.tg import sealed
from setup import system
from setup.manifest import Missing
from vm import build, firmware

HOME = WORK / "vm"
STATE = HOME / "state"
W, H, HEAD = 1920, 1080, 64
FRAME = W * H * 4
SHARED = 16 << 20  # bytes; the size of a PCI device's memory is a power of two
ADB = "127.0.0.1:5555"  # in the VM's own network
KEYS_AT, ROW, ROWS = 8 << 20, struct.Struct("<IIi4x"), 256  # vm/guest/keys.c
PARTITIONS = {"userdata": 256, "blackbox": 512, "cache": 128, "cali": 16, "factory": 16, "upgrade": 128}  # MB
KNOWN = {
    "console": "ttyAMA0",
    "printk.devkmsg": "on",
    "loglevel": "7",
    "audit": "0",
    "rdinit": "/tgemu/first",
    "security": "selinux",
    "androidboot.hardware": "e3t",
    "androidboot.selinux": "permissive",
    "androidboot.veritymode": "disabled",
    "androidboot.slot_suffix": "1",
    "androidboot.android_dt_dir": "/proc/device-tree/firmware_a/android/",
    "androidboot.hw_version": "02.02.01.00",
    "androidboot.mode": "normal",
    "androidboot.active": "00010000",
    "androidboot.secure_debug": "0",
}


class Machine(Hands):
    qemu: Any = None
    adb: Any = None

    def __init__(self, folder, fresh=False, ram=768):
        """folder: that of the run, where its log stays. ram: in MB."""
        self.firmware, self.folder, self.ram = firmware.found(), folder, ram
        if not build.KERNEL.exists():
            raise Missing("not built: ./tgemu setup vm")
        if lacks := system.missing(system.FOR_VM):
            raise Missing(f"some packages are missing: {system.how_to_install(lacks)}")
        HOME.mkdir(parents=True, exist_ok=True)
        self.alive = open(HOME / "lock", "w")
        try:
            fcntl.flock(self.alive, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Missing("a VM runs already, and two cannot share its partitions") from None
        self.dev, self.events = memory("vm"), 0
        if fresh:
            shutil.rmtree(STATE, ignore_errors=True)
        self.partitions()
        build.first_files(self.firmware / "rootfs", self.dev / "first.gz")
        with open(self.dev / "shared", "w+b") as f:
            f.truncate(SHARED)
            self.shared = mmap.mmap(f.fileno(), 0)
        self.shared[:HEAD] = struct.pack("<4sIIIII40x", b"TGFR", 0, W, H, W * 4, 0)

    def partitions(self):
        """Those that the goggles write to: empty at first, then as the last run left them."""
        STATE.mkdir(parents=True, exist_ok=True)
        if not (STATE / "vendor.img").exists():
            shutil.copy(self.firmware / "vendor.img", STATE / "vendor.part")
            (STATE / "vendor.part").rename(STATE / "vendor.img")
        for name, size in PARTITIONS.items():
            file = STATE / f"{name}.img"
            if file.exists():
                continue
            with tempfile.TemporaryDirectory(dir=STATE) as inside:
                if name == "userdata":
                    first_settings(pathlib.Path(inside))
                    usb = pathlib.Path(inside) / "tinkerglass/state/usb_mode"  # there is no USB here, and `tg` would wait for it
                    usb.parent.mkdir(parents=True)
                    usb.write_text("off\n")
                part = file.with_suffix(".part")
                part.unlink(missing_ok=True)
                words = ["mke2fs", "-q", "-F", "-t", "ext4", "-E", "root_owner=0:0", "-d", inside, part, f"{size}M"]
                subprocess.run(words, check=True)
                part.rename(file)

    def command(self):
        drives = [("system", self.firmware / "system.img", "readonly=on")]
        drives += [(name, STATE / f"{name}.img", "readonly=off") for name in ("vendor", *PARTITIONS)]
        # a network of its own, where nothing but 127.0.0.1 is, and in it the VM's adbd
        words: list[Any] = ["unshare", "--user", "--map-root-user", "--net", "sh", "-c", 'ip link set lo up && exec "$@"', "vm"]
        words += [
            "setpriv",
            "--pdeathsig",
            "KILL",
            "nice",
            "-n",
            "10",
            "qemu-system-aarch64",
            "-M",
            "virt,gic-version=3",
            "-cpu",
            "cortex-a55",
            "-smp",
            "4",
        ]
        words += ["-accel", "tcg,thread=multi,tb-size=256", "-m", str(self.ram), "-nodefaults", "-nographic", "-no-reboot"]
        for name, file, how in drives:
            words += ["-drive", f"file={file},format=raw,if=none,id={name},{how}"]
            words += ["-device", f"virtio-blk-device,drive={name},serial={name}"]
        words += ["-object", f"memory-backend-file,id=shared,share=on,mem-path={self.dev / 'shared'},size={SHARED}"]
        words += ["-device", "ivshmem-plain,memdev=shared,addr=1"]
        words += ["-netdev", f"user,id=net,restrict=on,hostfwd=tcp:{ADB}-:5555", "-device", "virtio-net-device,netdev=net"]
        words += ["-chardev", f"socket,id=console,path={self.dev / 'console'},server=on,wait=off,logfile={self.folder / 'console.log'}"]
        words += ["-serial", "chardev:console", "-kernel", build.KERNEL, "-initrd", self.dev / "first.gz"]
        return [*map(str, words), "-append", " ".join(f"{name}={value}" for name, value in KNOWN.items())]

    def start(self):
        with open(self.folder / "qemu.txt", "wb") as out:
            self.qemu = child.start(self.command(), stdin=subprocess.DEVNULL, stdout=out, stderr=out)

    def alone(self):
        """Has QEMU got the network of its own?"""
        with contextlib.suppress(OSError):
            return os.readlink(f"/proc/{self.qemu.pid}/ns/net") != os.readlink("/proc/self/ns/net")

    def connect(self):
        """A server of `adb` that knows only the VM: in its network, and shut off from USB (goggles/tg.py). What `tg` needs to use it."""
        Seen.until(self.alone, 10, "QEMU's network")
        home = self.folder / "home"
        home.mkdir()
        self.env = {**os.environ, "HOME": str(home), "ADB_LOCAL_TRANSPORT_MAX_PORT": "5553", "ANDROID_SERIAL": ADB}
        program = firmware.adb()
        with open(self.folder / "adb.txt", "wb") as out:
            words = [*sealed(self.qemu.pid), "setpriv", "--pdeathsig", "KILL", program, "server", "nodaemon"]
            self.adb = child.start(words, env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        return {"ADB": program, "ANDROID_SERIAL": ADB, "ADB_LOCAL_TRANSPORT_MAX_PORT": "5553"}

    def ask(self, *words, seconds=15):
        """What `adb` says, or nothing."""
        inside = ["nsenter", "-t", str(self.qemu.pid), "-U", "--preserve-credentials", "-n", firmware.adb(), *words]
        with contextlib.suppress(subprocess.TimeoutExpired):
            done = subprocess.run(inside, env=self.env, capture_output=True, timeout=seconds, check=False)
            return done.stdout.decode(errors="replace").strip()
        return ""

    def reached(self):
        """Is the VM's adbd there, as root?"""
        if self.ask("get-state") != "device":
            self.ask("connect", ADB)
        return self.ask("shell", "id", "-u") == "0"

    def drawn(self):
        """Has the UI shown a picture yet?"""
        return struct.unpack_from("<I", self.shared, 4)[0] > 0 and any(self.shared[HEAD : HEAD + FRAME])

    def event(self, kind, code, value):
        ROW.pack_into(self.shared, KEYS_AT + 16 + ROW.size * (self.events % ROWS), kind, code, value)
        self.events += 1
        struct.pack_into("<I", self.shared, KEYS_AT, self.events)

    def end(self):
        for process in (self.adb, self.qemu):
            if process:
                process.terminate()
                try:
                    process.wait(5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        self.shared.close()
        shutil.rmtree(self.dev, ignore_errors=True)
        self.alive.close()
