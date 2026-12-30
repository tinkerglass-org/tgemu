# SPDX-License-Identifier: AGPL-3.0-or-later
"""PID 1 of the rig: what the platform needs of Android's init, of DJI's boot script and of the kernel's input devices. Runs inside
(machine.py).

Properties are files in /dev/props, changed through one socket, and a change is answered when init has acted on it. Services come from
this file (DJI's UI) and from rc files that `ctl.loadrc` names. It ends with 10 to be started again (reboot) and with 11 when it is
switched off.
"""

import contextlib
import json
import mmap
import os
import pathlib
import re
import shlex
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

DEV = pathlib.Path("/dev")
PROPS = DEV / "props"
RIG_H = dict(re.findall(r"^#define (RIG_\w+) +(\S+)$", pathlib.Path("/system/rig.h").read_text(), re.M))
STATE, NAME, DEVICES = int(RIG_H["RIG_STATE"]), int(RIG_H["RIG_NAME"]), int(RIG_H["RIG_DEVICES"])
HELLO, GRAB = int(RIG_H["RIG_HELLO"], 16), int(RIG_H["RIG_GRAB"], 16)
EVENT = struct.Struct("<qqHHi")
UINPUT, STICK, FIRST = 1, 2, 3
SELINUX_AT, SELINUX_WORD = 0x17E6888, 0x01000100  # TinkerGlass's contract/firmware.json: enforcing
REBOOT, OFF = 10, 11
UI = ["/system/bin/dji_glasses", "-g", "-f"]
INPUTS = {0: "gpio-keys", 3: "omc_keys"}
MOTION = {5: "ext_touch", 6: "ext_key", 7: "wheel_keys"}
STOCK = {
    "ro.dji.build.version": "10.00.67.17",
    "ro.build.display.id": "tgemu",
    "ro.product.device": "zv902",
    "ro.product.name": "zv902",
    "sys.usb.config": "acm,adb",
    "sys.usb.state": "acm,adb",
}
ENV = {"PATH": "/system/bin:/usr/bin:/bin", "LD_LIBRARY_PATH": "/system/lib64", "HOME": "/data", "TMPDIR": "/tmp", "TZ": ":/etc/localtime"}

lock = threading.RLock()
over = threading.Event()
code = REBOOT


def log(text):
    with open("/dev/init.log", "a") as f:
        f.write(f"{time.clock_gettime(time.CLOCK_BOOTTIME):.3f} {text}\n")


def write(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# ---- the buttons: an input device is a set of readers, and whoever grabbed it is the only one that hears it ----


class Inputs:
    def __init__(self):
        self.readers = {}  # device: [socket]
        self.grabbed = {}
        with open(RIG_H["RIG_INPUT_STATE"].strip('"'), "w+b") as f:
            f.truncate(STATE * DEVICES)
            self.state = mmap.mmap(f.fileno(), STATE * DEVICES)
        for n, name in INPUTS.items():
            self.plug(n, name)
        s = socket.socket(socket.AF_UNIX)
        s.bind(RIG_H["RIG_INPUT_SOCKET"].strip('"'))
        s.listen(64)
        threading.Thread(target=self.accept, args=(s,), daemon=True).start()

    def plug(self, n, name):
        self.state[n * STATE : (n + 1) * STATE] = name.encode().ljust(NAME, b"\0") + bytes(STATE - NAME)
        os.mknod(DEV / f"input/event{n}")  # not open(): that one is ours for these names (goggles/ui/shim.c)

    def unplug(self, n):
        (DEV / f"input/event{n}").unlink(missing_ok=True)
        with lock:
            for s in self.readers.pop(n, []):
                s.shutdown(socket.SHUT_RDWR)
            self.grabbed.pop(n, None)

    def accept(self, s):
        while True:
            one, _ = s.accept()
            threading.Thread(target=self.serve, args=(one,), daemon=True).start()

    def serve(self, s):
        """One open device: first who it is, then what it writes."""
        device = None
        try:
            _, _, kind, device, reads = EVENT.unpack(s.recv(EVENT.size, socket.MSG_WAITALL))
            if kind != HELLO:
                return
            if reads:
                with lock:
                    self.readers.setdefault(device, []).append(s)
            s.send(b"\0")
            while len(raw := s.recv(EVENT.size, socket.MSG_WAITALL)) == EVENT.size:
                _, _, kind, key, value = EVENT.unpack(raw)
                if kind != GRAB:
                    self.event(3 + FIRST if device == UINPUT else device, kind, key, value)
                    continue
                with lock:
                    if value and self.grabbed.get(device) in (None, s):
                        self.grabbed[device] = s
                    elif not value and self.grabbed.get(device) is s:
                        del self.grabbed[device]
        except OSError:
            pass
        finally:
            with lock:
                if s in self.readers.get(device, []):
                    self.readers[device].remove(s)
                if self.grabbed.get(device) is s:
                    del self.grabbed[device]
            s.close()

    def event(self, device, kind, key, value):
        """A key that does not change is no event, as in the kernel; 2 is a repeat."""
        with lock:
            n = device - FIRST
            if kind == 1 and n >= 0 and value != 2:
                at = n * STATE + NAME + key // 8
                was = self.state[at] >> key % 8 & 1
                if was == value:
                    return
                self.state[at] = self.state[at] & ~(1 << key % 8) | value << key % 8
            now = time.time()
            raw = EVENT.pack(int(now), int(now % 1 * 1e6), kind, key, value)
            to = [self.grabbed[device]] if device in self.grabbed else self.readers.get(device, [])
            for s in to:
                with contextlib.suppress(OSError):
                    s.send(raw, socket.MSG_DONTWAIT)


# ---- services and rc files ----


class Services:
    def __init__(self):
        self.known = {"dji_glasses": {"argv": UI, "oneshot": False}}
        self.pids, self.actions = {}, []

    def start(self, name):
        with lock:
            one = self.known.get(name)
            if not one or name in self.pids:
                return bool(one)
            one["wanted"] = True
            try:
                pid = os.fork()
            except OSError as error:
                log(f"{name}: {error}")
                return False
            if not pid:
                self.become(one["argv"], name)
            self.pids[name] = pid
            log(f"started {name} ({pid})")
            put(f"init.svc.{name}", "running")
            return True

    @staticmethod
    def become(argv, name):
        os.setsid()
        os.umask(0o077)
        signal.pthread_sigmask(signal.SIG_SETMASK, [])
        out = os.open(f"/dev/log/{name}", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        null = os.open("/dev/null", os.O_RDONLY)
        os.dup2(null, 0), os.dup2(out, 1), os.dup2(out, 2)
        try:
            os.execve(argv[0], argv, ENV)
        except OSError as error:
            os.write(2, f"{argv[0]}: {error}\n".encode())
        os._exit(127)

    def stop(self, name):
        with lock:
            if name in self.known:
                self.known[name]["wanted"] = False
            pid = self.pids.get(name)
            put(f"init.svc.{name}", "stopping" if pid else "stopped")
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)

    def ended(self, pid, status):
        with lock:
            name = next((n for n, p in self.pids.items() if p == pid), None)
            if not name:
                return
            del self.pids[name]
            put(f"init.svc.{name}", "stopped")
            log(f"{name} ended with {status}")
            if self.known[name].get("wanted") and not self.known[name]["oneshot"]:
                put(f"init.svc.{name}", "restarting")
                threading.Timer(5, self.again, (name,)).start()

    def again(self, name):
        if self.known[name].get("wanted") and not over.is_set():
            self.start(name)

    def load(self, path):
        """Of an rc file: its services and its `on property:` blocks."""
        try:
            text = pathlib.Path(path).read_text()
        except OSError as error:
            log(f"{path}: {error}")
            return False
        block: Any = None
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            words = shlex.split(line)
            if words[0] == "service":
                block = (
                    self.known.setdefault(words[1], {"argv": words[2:], "oneshot": False})
                    if words[1] in self.known
                    else {"argv": words[2:], "oneshot": False}
                )
                self.known[words[1]] = block
            elif words[0] == "on":
                name, _, value = words[1].removeprefix("property:").partition("=")
                block = []
                self.actions.append((name, value, block))
            elif isinstance(block, dict):
                block["oneshot"] = block["oneshot"] or words[0] == "oneshot"
            elif block is not None:
                block.append(words)
        log(f"loaded {path}")
        return True

    def happened(self, name, value):
        for wanted, being, steps in list(self.actions):
            if wanted == name and being == value:
                for words in steps:
                    self.step(words)

    def step(self, words):
        verb, *rest = words
        if verb == "start":
            if rest[0] != "adbd":
                self.start(rest[0])
        elif verb == "setprop":
            change(rest[0], re.sub(r"\$\{([\w.]+)\}", lambda m: get(m[1]), rest[1]))
        elif verb == "mkdir":
            os.makedirs(rest[0], exist_ok=True)
        elif verb == "mount":  # functionfs: pipes for the endpoints, which the page holds the other ends of (usb.py)
            pipe(f"{rest[2]}/ep0")
            if rest[1].startswith("tgc"):
                threading.Timer(0.3, lambda: (pipe(f"{rest[2]}/ep1"), pipe(f"{rest[2]}/ep2"))).start()
        elif verb == "write":
            write(rest[0], rest[1] + "\n")
        elif verb == "symlink":
            pathlib.Path(rest[1]).parent.mkdir(parents=True, exist_ok=True)
            if not os.path.lexists(rest[1]):
                os.symlink(*rest)
        elif verb == "rm":
            pathlib.Path(rest[0]).unlink(missing_ok=True)


def pipe(path):
    with contextlib.suppress(FileExistsError):
        os.mkfifo(path, 0o660)


# ---- properties ----


def put(name, value):
    new = PROPS / f".{name}.{threading.get_ident()}"
    new.write_text(value)
    new.rename(PROPS / name)


def get(name):
    try:
        return (PROPS / name).read_text()
    except OSError:
        return ""


def change(name, value):
    """True when init took it."""
    global code
    log(f"{name}={value}")
    if name == "ctl.start":
        return services.start(value)
    if name == "ctl.stop":
        services.stop(value)
        return True
    if name == "ctl.loadrc":
        return services.load(value)
    if name == "sys.powerctl":
        code = OFF if value.startswith(("off", "shutdown")) else REBOOT
        threading.Timer(0.3, over.set).start()
        return True
    if name.startswith("ro.") and get(name):
        return False
    put(name, value)
    if name == "sys.usb.config":  # DJI's own actions for the modes that are not ours
        if value == "none":
            write("/sys/kernel/config/usb_gadget/g1/UDC", "\n")
            put("sys.usb.state", "none")
        elif not value.startswith("tinkerglass"):
            write("/sys/kernel/config/usb_gadget/g1/UDC", "f9100000.usb\n")
            put("sys.usb.state", value)
    services.happened(name, value)
    return True


def serve_properties():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    s.bind("/dev/socket/property_service")
    s.listen(32)
    while True:
        one, _ = s.accept()
        with one:
            try:
                name, _, value = one.recv(512).decode().partition("\n")
                one.send(b"0" if change(name, value) else b"1")
            except OSError as error:
                log(f"property: {error}")


# ---- what the page and the checks ask for ----

# the joystick's switches as the UI gets them; it passes them on through uinput
STICKS, BUTTONS = {"UP": 108, "DOWN": 103, "LEFT": 106, "RIGHT": 105}, {"BACK": 158, "OK": 28}


def serve_keys():
    """/dev/keys, the pipe that every UI behind the page has: "UP 1" is pressed, "UP 0" let go, "TAP" a double tap."""
    with os.fdopen(os.open("/dev/keys", os.O_RDWR)) as lines:  # both ways: it never ends
        for line in lines:
            name, _, down = line.strip().partition(" ")
            if name in STICKS:
                inputs.event(STICK, 1, STICKS[name], int(down))
            elif name in BUTTONS:
                inputs.event(FIRST, 1, BUTTONS[name], int(down))
                inputs.event(FIRST, 0, 0, 0)
            elif name == "TAP":
                inputs.event(STICK, 4, 10, 1)


def serve_control():
    """What only these goggles can, a JSON line each: {"head": [yaw, pitch, roll]}, {"motion": bool}, {"point": [x, y, pressed]},
    {"flight": "10"} (connected, armed), {"prop": [name, value]}."""
    s = socket.socket(socket.AF_UNIX)
    s.bind("/dev/socket/rig")
    s.listen(16)
    while True:
        one, _ = s.accept()
        threading.Thread(target=control, args=(one,), daemon=True).start()


def control(s):
    with s, s.makefile() as lines:
        for line in lines:
            ask = json.loads(line)
            if "head" in ask:
                head[:12] = struct.pack("<3f", *ask["head"])
            elif "motion" in ask:
                for n, motion in MOTION.items():
                    inputs.plug(n, motion) if ask["motion"] else inputs.unplug(n)
            elif "point" in ask:  # in pixels
                x, y, press = ask["point"]
                contact = [(3, 57, 1 if press else -1)] if press is not None else []
                for kind, axis, value in [(3, 53, x), (3, 54, y), *contact, (0, 0, 0)]:
                    inputs.event(FIRST + 5, kind, axis, value)
            elif "flight" in ask:
                write("/dev/flight", ask["flight"])
            elif "prop" in ask:
                change(*ask["prop"])
            s.sendall(b"ok\n")


# ---- power-on ----


def kernel():
    """The files of the kernel and the boot loader that the platform reads."""
    write("/dev/boot_id", pathlib.Path("/proc/sys/kernel/random/uuid").read_text())
    write("/dev/domain", "u:r:dji_services:s0")
    with open("/dev/mem", "wb") as f:
        f.truncate(0x1800000)
        f.seek(SELINUX_AT)
        f.write(struct.pack("<I", SELINUX_WORD))
    write("/sys/fs/selinux/enforce", "1")
    write("/sys/devices/platform/soc/soc:bootmode/bootmode", "0\n")
    write("/sys/kernel/config/usb_gadget/g1/UDC", "f9100000.usb\n")
    write("/sys/class/net/wlan0/address", "02:00:00:00:ab:12\n")
    for name in ("class/net/wlan0/phy80211", "module/sprdwl_ng", "module/cfg80211"):
        pathlib.Path(f"/sys/{name}").mkdir(parents=True, exist_ok=True)
    if len(pathlib.Path("/proc/net/dev").read_text().splitlines()) < 4:  # a network of our own, and no card in it yet
        subprocess.run(["ip", "link", "add", "wlan0", "type", "bridge"], check=False)
    subprocess.run("ip addr flush dev wlan0; ip link set wlan0 down", shell=True, check=False, stderr=subprocess.DEVNULL)
    if not pathlib.Path("/dev/clock_shift").exists():
        write("/dev/clock_shift", "\0" * 8)
    with open("/dev/head", "wb") as f:
        f.write(bytes(12))


def selinux():
    """The mode that the kernel says follows its memory a moment later (seen on the goggles, selinux.c)."""
    with open("/dev/mem", "rb") as f:
        m = mmap.mmap(f.fileno(), 0x1800000, prot=mmap.PROT_READ)
    was = 1
    while True:
        time.sleep(0.05)
        now = m[SELINUX_AT + 1]
        if now != was:
            pathlib.Path("/sys/fs/selinux/enforce").write_text(str(now))
            was = now


inputs: Any = None
services: Any = None
head: Any = None


def saved_command():
    """DJI's boot script runs a command line that upgrade_test saved before, once: tgd plants its start there (boot.c)."""
    folder = pathlib.Path("/cache/upgrade_test")
    tag, block = folder / "upgrade_info", folder / "UP_INFO_BLK_UP_TEST_SAVED_CMD"
    try:
        size = int(re.search(r"upgrade_tag:client_saved_cmd_size\s*\nvalue:(?:0x)?([0-9a-fA-F]+)", tag.read_text())[1], 16)  # ty: ignore[not-subscriptable]
        line = block.read_bytes()
    except (OSError, TypeError):
        return
    tag.unlink()
    block.unlink()
    if len(line) < size or size >= 4096:
        return
    log(f"saved command: {line[:size].decode()}")
    subprocess.run(["/system/bin/sh", "-c", line[:size].decode()], env=ENV, check=False)


def tied():
    """Pipe 3 closes when the holder of the goggles ends: so do we."""
    os.read(3, 1)
    os._exit(OFF)


def reap():
    while not over.is_set():
        try:
            pid, status = os.waitpid(-1, 0)
        except ChildProcessError:
            time.sleep(0.05)
            continue
        services.ended(pid, os.waitstatus_to_exitcode(status))


def main():
    write("/proc/self/oom_score_adj", "500")  # when memory is short one of ours goes, not the program that serves the flash
    for folder in ("props", "input", "socket", "display", "log", "usb-ffs"):
        (DEV / folder).mkdir(exist_ok=True)
    kernel()
    for name, value in STOCK.items():
        put(name, value)
    global inputs, services, head
    inputs, services = Inputs(), Services()
    with open("/dev/head", "r+b") as f:
        head = mmap.mmap(f.fileno(), 12)
    # subprocess.run waits for its own child: only what is started by fork here is reaped by hand
    for work in (tied, selinux, serve_properties, serve_keys, serve_control):
        threading.Thread(target=work, daemon=True).start()
    services.start("dji_glasses")
    write("/dev/up", "1")
    after = float(sys.argv[1]) if len(sys.argv) > 1 else 2.0
    time.sleep(after)
    saved_command()
    threading.Thread(target=reap, daemon=True).start()
    over.wait()
    log(f"ends with {code}")
    os.kill(-1, signal.SIGKILL)
    os._exit(code)


main()
