# SPDX-License-Identifier: AGPL-3.0-or-later
"""DJI's UI with TinkerGlass, started by the platform's own tgd, in a bubblewrap sandbox: the firmware as /system, a copy of its /vendor,
folders of ours as /data, /cache and /blackbox, and no network but 127.0.0.1.

DJI's programs are ARM code; the kernel starts them with qemu. The shims (dji/shim) answer for the hardware and services that are not
here. They lie in a folder with the loader's own name in its path, so that the platform's loader does not take them for mods.
"""

import contextlib
import fcntl
import mmap
import os
import pathlib
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import threading
import time
from typing import Any

from chain import child
from chain.paths import WORK
from dji import firmware
from dji.build import HERE, SHIMS, STAGE
from goggles.seen import memory
from setup import system
from setup.manifest import Missing

HOME = WORK / "dji"
STATE = HOME / "state"
W, H, HEAD = 1920, 1080, 64
FRAME = W * H * 4
INSIDE = "/shims/lib/loader.so"
PRELOAD = [
    "prop",
    "log",
    "prio",
    "input",
    "binder",
    "ion",
    "display",
    "media",
    "xattr",
    "mount",
    "buzzer",
    "product",
    "battery",
    "uav",
    "mcu",
    "telemetry",
]
KEYS = {"BACK": 158, "OK": 28, "UP": 108, "DOWN": 103, "LEFT": 106, "RIGHT": 105}  # TinkerGlass's contract/device.json, as the UI gets them
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
# DJI's product numbers. An air unit gets DJI's small OSD, a whole drone the full one
AIRCRAFT = {
    "o4-pro": 141,
    "o4": 140,
    "o3": 124,
    "avata": 289,
    "avata2": 152,
    "avata360": 159,
    "neo": 182,
    "neo2": 158,
    "air3": 120,
    "mini4-pro": 126,
}
STARTED = re.compile(rb"^pid=(\d+)\nstart=(\d+)\n")


def qemu():
    """What the sandbox needs so that the kernel finds qemu in it: nothing, where the kernel holds the program open already.
    Both the 64-bit interpreter for DJI's programs and the 32-bit one for the firmware's busybox scripts are bound."""
    known = system.arm()
    if not known:
        raise Missing(f"this computer cannot start ARM programs: {system.how_to_install(['ARM programs'])}")
    program, everywhere = known
    files: dict[str, pathlib.Path] = {}

    def add(interpreter, bind_path):
        files[str(bind_path)] = interpreter
        said = subprocess.run(["ldd", interpreter], capture_output=True, text=True, check=False).stdout
        files.update({name: pathlib.Path(name) for name in re.findall(r"(/\S+) \(0x", said)})
        for name in list(files):  # qemu ends its threads with it, and only then asks for it
            if pathlib.PurePath(name).name.startswith("libc.so") and (gcc := pathlib.Path(name).with_name("libgcc_s.so.1")).exists():
                files[str(gcc)] = gcc

    if not everywhere:
        add(program.resolve(), program)
    try:
        lines = pathlib.Path("/proc/sys/fs/binfmt_misc/qemu-arm").read_text().splitlines()
        arm = pathlib.Path(next(line.split()[1] for line in lines if line.startswith("interpreter ")))
        add(arm.resolve(), arm)
    except (OSError, StopIteration):
        pass
    return [word for name, file in files.items() for word in ("--ro-bind", str(file.resolve()), name)]


def namespaces(pid):
    return [os.readlink(f"/proc/{pid}/ns/{kind}") for kind in ("user", "net")]


def below(pid):
    """The process and all that it started."""
    parents = {}
    for stat in pathlib.Path("/proc").glob("[0-9]*/stat"):
        with contextlib.suppress(OSError):
            parents[int(stat.parent.name)] = int(stat.read_text().rpartition(")")[2].split()[1])
    out, todo = [], [pid]
    while todo:
        out.append(todo.pop())
        todo += [one for one, parent in parents.items() if parent == out[-1]]
    return out


class Sandbox:
    ui: Any = None

    def __init__(self, folder, aircraft="o4-pro", fresh=False, linked=False, modem_state=None):
        """folder: that of the run, where the logs stay. linked: a flight feeds the video plane, so an O4 is present."""
        if aircraft not in AIRCRAFT and not aircraft.isdigit():
            raise Missing(f"no aircraft {aircraft}; there are {', '.join(AIRCRAFT)}, or a product number of DJI's")
        self.product = AIRCRAFT.get(aircraft) or int(aircraft)
        self.modem_state = modem_state if modem_state is not None else 4 if linked else 6
        self.system = firmware.found()
        if not (STAGE / "index").exists():
            raise Missing("not built: ./tgemu setup dji")
        HOME.mkdir(parents=True, exist_ok=True)
        self.lock = open(HOME / "lock", "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Missing("DJI's UI is running already; there can be one") from None
        self.folder, self.qemu, self.ended = folder, qemu(), threading.Event()
        self.dev = memory("dji")
        self.prepare(fresh)

    def prepare(self, fresh):
        if fresh:
            firmware.remove(STATE)
        for name in ("data", "cache", "blackbox"):
            (STATE / name).mkdir(parents=True, exist_ok=True)
        if not (STATE / "vendor").exists():
            shutil.copytree(self.system / "vendor-root", STATE / "vendor", symlinks=True)
            firmware.writable(STATE / "vendor")
        for stale in ("health", "ui.state", "ui.state.req"):
            (STATE / "data/tinkerglass/run" / stale).unlink(missing_ok=True)
        shims = self.dev / "shims/lib/loader.so"
        shutil.copytree(SHIMS, shims)
        shutil.copy(HERE / "launcher", self.dev / "launcher")
        shutil.copy(HERE / "services", self.dev / "shims/services")
        (self.dev / "shims/dji_glasses.real").touch()
        (self.folder / "service-logs").mkdir(exist_ok=True)
        known = {"ro.boot.mode": "normal", "dji.goggles.mode": "released", "persist.sys.timezone": "GMT"}
        for file in (self.system / "sysroot/build.prop", self.system / "vendor-root/build.prop"):
            if file.exists():
                lines = [line.strip().partition("=") for line in file.read_text(errors="replace").splitlines()]
                known |= {name: value for name, is_one, value in lines if is_one and not name.startswith("#")}
        (self.dev / "shims/props").write_text("".join(f"{name}={value}\n" for name, value in known.items()))
        for name, size in (("binder", 2 << 20), ("ion", 2 << 20), ("dji_c2d", 1 << 20)):
            with open(self.dev / name, "wb") as f:
                f.truncate(size)
        self.tmp = self.dev / "tmp"
        self.tmp.mkdir()
        for name in ("event0", "event3", "tmp/keys.fifo"):
            os.mkfifo(self.dev / name)
        self.events = os.open(self.tmp / "keys.fifo", os.O_RDWR)
        with open(self.tmp / "frame", "w+b") as f:
            f.truncate(HEAD + FRAME)
            self.frame = mmap.mmap(f.fileno(), 0)
        self.frame[:HEAD] = struct.pack("<4sIIIII40x", b"TGFR", 0, W, H, W * 4, 0)
        (self.folder / "dji.log").touch()
        self.first_settings()
        self.service_props()

    def service_props(self):
        """The properties the real boot script sets to start DJI's background services (product_config.sh)."""
        props = self.dev / "shims/props"
        lines = props.read_text().splitlines()
        names = {line.partition("=")[0] for line in lines if "=" in line}
        add = {
            "dji.system_service": "1",
            "dji.configstore": "1",
            "dji.config_store": "1",
            "dji.arhome_service": "1",
            "dji.charger_service": "1",
            "dji.agent_service": "1",
            "dji.amt_service": "1",
            "dji.media_server": "1",
            "dji.media_player": "1",
            "dji.network_service": "1",
            "dji.blackbox_service_v2": "1",
        }
        props.write_text("\n".join([*lines, *(f"{name}={value}" for name, value in add.items() if name not in names)]) + "\n")

    def first_settings(self):
        """What the first pages of new goggles write: English, and the tour is over. The owner's TinkerGlass settings are
        written too: without them a fresh sandbox has the black background and grey status icons instead of the real home's."""
        config = STATE / "data/tinkerglass/config"
        config.mkdir(parents=True, exist_ok=True)
        for mod, lines in (
            ("background", "picture=Stars\n"),
            ("themes", "palette=DJI\n"),
            ("core.display", "status_icons=active\n"),
            ("sounds", "volume=10\nsound=Tick\n"),
        ):
            file = config / f"{mod}.conf"
            if not file.exists():
                file.write_text(lines)
        if (STATE / "data/us.db").exists():
            return
        with contextlib.closing(sqlite3.connect(STATE / "data/us.db")) as known, known:
            known.execute("create table user_settings_kv(name text primary key, value integer)")
            known.executemany("insert into user_settings_kv values (?, ?)", (("language", 2), ("novice_guidance", 1)))

    def command(self, *words):
        top, dev, shims = self.system / "sysroot", self.dev, ":".join(f"{INSIDE}/{name}.so" for name in PRELOAD)
        binds = [
            ("--ro-bind", top, "/system"),
            ("--ro-bind", top / "etc", "/etc"),
            ("--bind", STATE / "vendor", "/vendor"),
            *(("--bind", STATE / name, f"/{name}") for name in ("data", "cache", "blackbox")),
            ("--ro-bind", dev / "shims", "/shims"),
            ("--bind", self.tmp, "/tmp"),
            ("--bind", self.folder / "dji.log", "/tmp/dji.log"),
            ("--bind", self.folder / "service-logs", "/tmp/service-logs"),
            ("--dev", "/dev"),
            ("--proc", "/proc"),
            *(("--bind", dev / name, f"/dev/{name}") for name in ("binder", "ion", "dji_c2d")),
            ("--bind", dev / "ion", "/dev/ion0"),
            *(("--bind", dev / name, f"/dev/input/{name}") for name in ("event0", "event3")),
            ("--ro-bind", dev / "launcher", "/system/bin/dji_glasses"),
            ("--ro-bind", top / "bin/dji_glasses", "/shims/dji_glasses.real"),
        ]
        known = {
            "PATH": "/system/bin:/system/xbin",
            "ANDROID_ROOT": "/system",
            "ANDROID_DATA": "/data",
            "LD_PRELOAD": shims,
            "TGEMU_APP_PRELOAD": shims,
            "TGEMU_PRODUCT_CODE": str(self.product),
            "TGEMU_UAV_MODEM_STATE": str(self.modem_state),
        }
        # root of its own namespace: so nsenter can bring it telemetry
        inside = ["--unshare-all", "--die-with-parent", "--clearenv", "--unshare-user", "--uid", "0", "--gid", "0"]
        flat = [str(word) for bind in binds for word in bind]
        names = [word for name, value in known.items() for word in ("--setenv", name, value)]
        return ["nice", "-n", "19", "bwrap", *inside, *flat, *self.qemu, *names, *words]

    def install(self):
        """The platform with its mods, by its own tgd, when another one is there than was built."""
        index, there = (STAGE / "index").read_text(), STATE / "vendor/tinkerglass"
        if (there / "current/index").exists() and (there / "current/index").read_text() == index:
            return
        print("installing TinkerGlass", flush=True)
        shutil.rmtree(there, ignore_errors=True)
        tmp = STATE / "data/tinkerglass/tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        stage = tmp / f"stage-{secrets.token_hex(8)}"
        shutil.copytree(STAGE, stage)
        inside = f"/data/tinkerglass/tmp/{stage.name}"
        done = subprocess.run(
            self.command(f"{inside}/files/bin/tgd", "commit", inside), capture_output=True, text=True, timeout=180, check=False
        )
        if done.returncode:
            raise Missing(f"tgd commit failed ({done.returncode}): {(done.stdout + done.stderr).strip()[-1000:]}")

    def start(self):
        self.install()
        with open(self.folder / "tgd.txt", "wb") as out:
            words = self.command("/shims/services", "/vendor/tinkerglass/current/bin/tgd", "start")
            self.ui = child.start(words, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        threading.Thread(target=self.same_starts, daemon=True).start()

    def drawn(self):
        """Has the UI shown a picture yet?"""
        return struct.unpack_from("<I", self.frame, 4)[0] > 0 and any(self.frame[HEAD : HEAD + FRAME])

    def inside(self):
        """A process in the sandbox's network."""
        mine = namespaces("self")
        for pid in below(self.ui.pid):
            with contextlib.suppress(OSError):
                if all(one != other for one, other in zip(namespaces(pid), mine, strict=True)):
                    return pid
        return None

    def event(self, kind, code, value):
        os.write(self.events, struct.pack("<qqHHi", 0, 0, kind, code, value))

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

    def same_starts(self):
        """A program tells in its status file when it started, and others believe it only if /proc says the same. In qemu its own
        /proc/self/stat gives another time than /proc/PID/stat does to the others, so the files get the one that the others see."""
        run, seen, look = STATE / "data/tinkerglass/run", {}, 0.0
        while not self.ended.wait(0.03):
            if time.monotonic() > look:
                seen, look = self.starts(), time.monotonic() + 0.25
            for file in run.rglob("*"):
                if file.name not in ("state", "status") and file.suffix != ".state":
                    continue
                with contextlib.suppress(OSError):
                    data = b"" if file.is_symlink() or file.stat().st_size > 2048 else file.read_bytes()
                    said = STARTED.match(data)
                    right = said and seen.get(int(said[1]))
                    if not said or not right or right == said[2]:
                        continue
                    new = file.with_name(f".{file.name}.tgemu")
                    new.write_bytes(data[: said.start(2)] + right + data[said.end(2) :])
                    new.chmod(0o644)
                    if file.read_bytes() == data:
                        new.replace(file)
                    else:
                        new.unlink()

    def starts(self):
        """{process as the sandbox numbers it: when it started, as /proc says it}"""
        out = {}
        for pid in below(self.ui.pid):
            with contextlib.suppress(OSError, IndexError):
                inside = re.findall(r"^NSpid:.*\s(\d+)$", pathlib.Path(f"/proc/{pid}/status").read_text(), re.MULTILINE)
                out[int(inside[0])] = pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19].encode()
        return out

    def end(self):
        self.ended.set()
        if self.ui:
            self.ui.terminate()
            try:
                self.ui.wait(3)
            except subprocess.TimeoutExpired:
                self.ui.kill()
                self.ui.wait()
        os.close(self.events)
        self.frame.close()
        shutil.rmtree(self.dev, ignore_errors=True)
        self.lock.close()
