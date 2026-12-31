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
import struct
import subprocess
import threading
import time
from typing import Any

from chain import child
from chain.paths import WORK
from dji import firmware
from dji.build import HERE, SHIMS
from dji.hands import EV_KEY, EV_SYN, KEYS, Hands, first_settings
from goggles import control
from goggles.head import Head
from goggles.inputs import FIRST, Inputs
from goggles.seen import memory
from setup import system
from setup.manifest import Missing

HOME = WORK / "dji"
STATE = HOME / "state"
W, H, HEAD = 1920, 1080, 64
FRAME = W * H * 4
INSIDE = "/shims/lib/loader.so"
SHELL = {"PATH": "/system/bin:/system/xbin", "ANDROID_ROOT": "/system", "ANDROID_DATA": "/data"}
FOR_SHELL = ("prop.so", "input.so", "mcu.so", "mount.so", "xattr.so")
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
GPIO, TOUCH, OMC = 0, 1, 3  # the input devices (goggles/inputs.py)
NEAR, FAR = 30000, 100  # what the wear sensor says: made up, far beyond both of the limits that DJI's UI has for it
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


class Sandbox(Hands):
    ui: Any = None

    def __init__(self, folder, aircraft="o4-pro", fresh=False, linked=False, state=STATE, built=HERE):
        """folder: that of the run, where the logs stay. linked: a flight feeds the video plane, so an O4 is present. state: the folder
        with /data, /vendor and the others, which one UI at a time can use. built: where the platform is (dji/build.py)."""
        if aircraft not in AIRCRAFT and not aircraft.isdigit():
            raise Missing(f"no aircraft {aircraft}; there are {', '.join(AIRCRAFT)}, or a product number of DJI's")
        self.product = AIRCRAFT.get(aircraft) or int(aircraft)
        self.system = firmware.found()
        self.state, self.stage, self.platform = pathlib.Path(state), built / "stage", built / "platform"
        if not (self.stage / "index").exists() or not (SHIMS / "input.so").exists():
            raise Missing("not built: ./tgemu setup dji")
        self.state.mkdir(parents=True, exist_ok=True)
        self.lock = open(self.state.with_name(f"{self.state.name}.lock"), "a+")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.lock.seek(0)
            raise Missing(
                f"DJI's UI runs already with {self.state}: {self.lock.read().strip()}. For another one beside it: --state NAME"
            ) from None
        self.lock.truncate(0)
        self.lock.write(f"process {os.getpid()}, {folder}\n")
        self.lock.flush()
        self.folder, self.qemu, self.ended = folder, qemu(), threading.Event()
        self.dev = memory("dji")
        self.prepare(fresh)
        self.head = Head(self.tmp / "head")
        self.flight("10" if linked else "00")
        self.wear(True)
        self.does = {"head": self.head.ask, "flight": self.flight, "wear": self.wear}
        threading.Thread(target=control.serve, args=(self.dev / "control", self.does), daemon=True).start()

    def prepare(self, fresh):
        if fresh:
            firmware.remove(self.state)
        for name in ("data", "cache", "blackbox"):
            (self.state / name).mkdir(parents=True, exist_ok=True)
        if not (self.state / "vendor").exists():
            shutil.copytree(self.system / "vendor-root", self.state / "vendor", symlinks=True)
            firmware.writable(self.state / "vendor")
        for stale in ("health", "ui.state", "ui.state.req"):
            (self.state / "data/tinkerglass/run" / stale).unlink(missing_ok=True)
        shims = self.dev / "shims/lib/loader.so"
        shutil.copytree(SHIMS, shims)
        shutil.copy(HERE / "launcher", self.dev / "launcher")
        shutil.copy(HERE / "services", self.dev / "shims/services")
        (self.dev / "shims/dji_glasses.real").touch()
        for name in FOR_SHELL:
            for lib, file in (("$LIB", SHIMS / name), *((lib, HERE / "nothing.so") for lib in ("lib64", "lib/x86_64-linux-gnu"))):
                (there := self.dev / "shims" / lib / "shell" / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(file, there)
        (self.dev / "enforce").write_text("0")
        (self.dev / "shims/domain").write_text("u:r:dji_services:s0")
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
        (self.dev / "input").mkdir()
        self.inputs = Inputs(self.dev / "input")
        with open(self.tmp / "frame", "w+b") as f:
            f.truncate(HEAD + FRAME)
            self.frame = mmap.mmap(f.fileno(), 0)
        self.frame[:HEAD] = struct.pack("<4sIIIII40x", b"TGFR", 0, W, H, W * 4, 0)
        (self.folder / "dji.log").touch()
        self.first_settings()
        self.service_props()

    def service_props(self):
        """The properties that are in no build.prop: those with which the boot script starts DJI's background services
        (product_config.sh), and the version."""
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
            "ro.dji.build.version": "10.00.67.17",  # on the goggles their init sets it: TinkerGlass's contract/firmware.json
        }
        props.write_text("\n".join([*lines, *(f"{name}={value}" for name, value in add.items() if name not in names)]) + "\n")

    def first_settings(self):
        """What the first pages of new goggles write: English, and the tour is over. TinkerGlass gets settings
        too: without them a fresh sandbox has a black background and grey status icons."""
        config = self.state / "data/tinkerglass/config"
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
        first_settings(self.state / "data")

    def env(self):
        return {
            **SHELL,
            "TGEMU_APP_PRELOAD": ":".join(f"{INSIDE}/{name}.so" for name in PRELOAD),
            "TGEMU_PRODUCT_CODE": str(self.product),
        }

    def command(self, *words):
        top, dev = self.system / "sysroot", self.dev
        binds = [
            ("--ro-bind", top, "/system"),
            ("--ro-bind", top / "etc", "/etc"),
            ("--bind", self.state / "vendor", "/vendor"),
            *(("--bind", self.state / name, f"/{name}") for name in ("data", "cache", "blackbox")),
            ("--ro-bind", dev / "shims", "/shims"),
            ("--bind", self.tmp, "/tmp"),
            ("--bind", self.folder / "dji.log", "/tmp/dji.log"),
            ("--bind", self.folder / "service-logs", "/tmp/service-logs"),
            ("--dev", "/dev"),
            ("--proc", "/proc"),
            *(("--bind", dev / name, f"/dev/{name}") for name in ("binder", "ion", "dji_c2d")),
            ("--bind", dev / "ion", "/dev/ion0"),
            ("--bind", dev / "input", "/dev/input"),
            ("--ro-bind", dev / "enforce", "/sys/fs/selinux/enforce"),
            ("--ro-bind", dev / "launcher", "/system/bin/dji_glasses"),
            ("--ro-bind", top / "bin/dji_glasses", "/shims/dji_glasses.real"),
        ]
        known = {**self.env(), "LD_PRELOAD": self.env()["TGEMU_APP_PRELOAD"]}
        # root of its own namespace: so nsenter can bring it telemetry
        inside = ["--unshare-all", "--die-with-parent", "--clearenv", "--unshare-user", "--uid", "0", "--gid", "0"]
        flat = [str(word) for bind in binds for word in bind]
        names = [word for name, value in known.items() for word in ("--setenv", name, value)]
        return ["nice", "-n", "19", "bwrap", *inside, *flat, *self.qemu, *names, *words]

    def put(self, name, text):
        """A whole file at once for the shims."""
        part = self.tmp / f"{name}.new"
        part.write_text(text)
        part.replace(self.tmp / name)

    def flight(self, what):
        """ "10": connected, armed. As the rig has it."""
        if what not in ("00", "10", "11"):
            raise ValueError(f"flight is 00 (gone), 10 (connected) or 11 (armed), not {what}")
        self.put("flight", what)

    def wear(self, on):
        """On the face, or taken off."""
        self.put("wear", str(NEAR if on else FAR))

    def install(self):
        """The platform with its mods, by its own tgd, when another one was built since the last time. What `tg` changed after
        that stays."""
        index, there, last = (self.stage / "index").read_text(), self.state / "vendor/tinkerglass", self.state / "installed"
        if (there / "current/index").exists() and last.exists() and last.read_text() == index:
            return
        print("installing TinkerGlass", flush=True)
        shutil.rmtree(there, ignore_errors=True)
        tmp = self.state / "data/tinkerglass/tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        stage = tmp / f"stage-{secrets.token_hex(8)}"
        shutil.copytree(self.stage, stage)
        inside = f"/data/tinkerglass/tmp/{stage.name}"
        done = subprocess.run(
            self.command(f"{inside}/files/bin/tgd", "commit", inside), capture_output=True, text=True, timeout=180, check=False
        )
        if done.returncode:
            raise Missing(f"tgd commit failed ({done.returncode}): {(done.stdout + done.stderr).strip()[-1000:]}")
        last.write_text(index)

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

    def enter(self):
        """Before a command of the goggles' shell, for goggles/adb.py, which is in the sandbox's user and network namespaces already.

        It has the shims that `tg` and a session started by it need themselves; the UI's are named in TGEMU_APP_PRELOAD. A qemu that
        is no static program has this computer's loader read LD_PRELOAD too, and complain about ARM libraries where `tg` reads. Only
        that loader knows what $LIB is, and it finds an empty library there."""
        names = [f"{name}={value}" for name, value in {**self.env(), "HOME": "/data"}.items()]
        shims = ":".join(f"/shims/$LIB/shell/{name}" for name in FOR_SHELL)
        into = ["env", "-i", *names, shutil.which("nsenter"), "-t", str(self.inside()), "-m", "-p", "-r", "-w"]
        return [*into, "/system/bin/sh", "-c", f"export LD_PRELOAD='{shims}'; exec \"$@\"", "sh"]

    def event(self, kind, code, value):
        n = TOUCH if kind != EV_KEY else GPIO if code in (KEYS["BACK"], KEYS["OK"]) else OMC
        self.inputs.event(FIRST + n, kind, code, value)
        if kind == EV_KEY:
            self.inputs.event(FIRST + n, EV_SYN, 0, 0)

    def same_starts(self):
        """A program tells in its status file when it started, and others believe it only if /proc says the same. In qemu its own
        /proc/self/stat gives another time than /proc/PID/stat does to the others, so the files get the one that the others see."""
        run, seen, look = self.state / "data/tinkerglass/run", {}, 0.0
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
        self.frame.close()
        shutil.rmtree(self.dev, ignore_errors=True)
        self.lock.close()
