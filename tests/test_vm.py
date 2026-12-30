# SPDX-License-Identifier: AGPL-3.0-or-later
"""The VM without a firmware: the archive of its first files, the buttons as vm/guest/keys.c reads them, a copy from made-up goggles, and
what is brought out of the VM about TinkerGlass."""

import json
import os
import pathlib
import re
import struct
import subprocess
import sys
import tempfile
from typing import Any
from unittest import mock

from chain.paths import ROOT
from goggles.seen import Failed, Seen
from setup import recipes
from setup.manifest import Missing
from vm import build, firmware, machine, mods, run

ADB = r"""#!/bin/sh
cd "$GOGGLES" || exit 1
case "$*" in
  *getprop*) echo "${BUILD:-38460}" ;;
  *mounts) printf '/dev/dm-0 /system ext4 ro,relatime 0 0\n/dev/p16 /vendor ext4 %s,relatime 0 0\n' "${RIGHTS:-ro}" ;;
  *sha256sum*) sha256sum "./${3#/dev/}" ;;
  *tar*) tar -c init init.rc sbin ;;
  *) cat "./${3#/dev/}" ;;
esac
"""


def first_files(work):
    rootfs, ours, out = work / "rootfs", work / "ours", work / "out"
    for folder in (rootfs / "sbin", ours, out):
        folder.mkdir(parents=True)
    (rootfs / "init").write_bytes(b"DJI's")
    (rootfs / "init").chmod(0o775)
    (rootfs / "init.rc").write_text("on init")
    (rootfs / "file_fstab_a").write_text("DJI's")
    (rootfs / "sbin/ueventd").symlink_to("../init")
    (ours / "first").write_bytes(b"ours")
    build.OURS = ours
    build.first_files(rootfs, work / "first.gz")
    archive = subprocess.run(["gzip", "-dc", work / "first.gz"], capture_output=True, check=True).stdout
    subprocess.run(["busybox", "cpio", "-idm"], input=archive, cwd=out, capture_output=True, check=True)
    assert (out / "init").read_bytes() == b"DJI's" and (out / "tgemu/first").read_bytes() == b"ours"
    assert (out / "init.rc").read_text().split("\n") == ["on init", "import /tgemu/tgemu.rc", ""]
    assert not (out / "init").stat().st_mode & 0o022, "init reads no file that others may write"
    assert (out / "sbin/ueventd").readlink() == pathlib.Path("../init")
    assert (out / "file_fstab_a").read_text() == build.FSTAB and (out / "system").is_dir()
    same = f"SELINUX_AT, SELINUX_WORD = 0x{build.SELINUX_AT:X}, 0x{build.SELINUX_WORD:08X} "
    assert same in (ROOT / "goggles/init.py").read_text(), "one address in both"
    print("ok   the first files")


def buttons():
    text = (ROOT / "vm/guest/keys.c").read_text()
    said = dict(re.findall(r"#define (\w+)\s+\(?([\d <]+)\)?", text))
    known: Any = object.__new__(machine.Machine)
    known.shared, known.events = bytearray(machine.SHARED), 0
    for _ in range(machine.ROWS):
        known.event(3, 53, -1)
    known.key("BACK", True)
    number, shift = map(int, said["AT"].split("<<"))
    at = number << shift
    assert at == machine.KEYS_AT >= machine.HEAD + machine.FRAME and int(said["ROWS"]) == machine.ROWS
    assert struct.unpack_from("<I", known.shared, at)[0] == machine.ROWS + 1
    assert struct.unpack_from("<IIi", known.shared, at + 16) == (1, 158, 1), "the first row again after the last"
    assert struct.unpack_from("<IIi", known.shared, at + 16 + 16) == (3, 53, -1)
    print("ok   the buttons")


def copying(work):
    top = work / "goggles"
    (top / "sbin").mkdir(parents=True)
    for name in ("dm-0", "p16", "init", "init.rc", "sbin/a"):
        (top / name).write_text(name)
    (work / "adb").write_text(ADB)
    (work / "adb").chmod(0o755)
    os.environ["GOGGLES"] = str(top)
    for wrong, why in (({"BUILD": "1"}, "Nothing was copied"), ({"RIGHTS": "rw"}, "not mounted read-only")):
        os.environ.update(wrong)
        try:
            firmware.copy()
            raise AssertionError(f"copied with {wrong}")
        except Missing as error:
            assert why in str(error), error
        for name in wrong:
            del os.environ[name]
    assert not (work / "copy").exists()
    firmware.copy()
    here = firmware.found()
    assert (here / "system.img").read_text() == "dm-0" and (here / "vendor.img").read_text() == "p16"
    assert (here / "rootfs/sbin/a").read_text() == "sbin/a"
    print("ok   the copy")


def kernel(work):
    """vm/guest/kernel.c as a library of this computer: the parts that are not ARM's."""
    text = (ROOT / "vm/guest/kernel.c").read_text()
    before, _, _ = text.partition("/* `mrs xN")
    mode = work / "bootmode"
    mode.write_text("0\n")
    for ours, here in (("/tgemu/bootmode", mode), ("/dev/tgemu_mem", mode), ("/dev/sysv", work)):
        before = before.replace(ours, str(here))
    (work / "kernel.c").write_text(before)
    for name in ("tgd", "dji_glasses"):
        words = ["-shared", "-fPIC", "-U_FORTIFY_SOURCE", f'-Dgetprogname()="/a/{name}"', "-o", work / f"{name}.so", work / "kernel.c"]
        subprocess.run(["cc", *words], check=True)
    script = """
import ctypes, os
c = ctypes.CDLL(None, use_errno=True)
c.shmat.restype, c.shmat.argtypes = ctypes.c_void_p, (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
c.shmdt.argtypes = (ctypes.c_void_p,)
one = c.shmget(0x1234, 4096, 0o1666)
a, b = c.shmat(one, None, 0), c.shmat(one, None, 0)
ctypes.memmove(a, b"seen", 4)
assert a != b and ctypes.string_at(b, 4) == b"seen", "one memory at two places"
assert c.shmdt(a) == 0 and c.shmdt(a) == -1 and c.shmctl(one, 0, None) == 0 and c.shmget(0x1234, 1, 0) == -1
file = c.open(b"/sys/devices/platform/soc/soc:bootmode/bootmode", 0)
assert os.read(file, 9) == b"0\\n"
"""
    memory = """
file = c.open(b"/dev/mem", 0)
assert (file >= 0 and os.read(file, 9) == b"0\\n") == TGD, "only tgd gets the file"
"""
    for name in ("tgd", "dji_glasses"):
        env = {**os.environ, "LD_PRELOAD": str(work / f"{name}.so")}
        said = script + memory.replace("TGD", str(name == "tgd"))
        subprocess.run([sys.executable, "-c", said], env=env, check=True)
    print("ok   what Google's kernel lacks")


def built_again():
    """Every file of ours that vm/build.py compiles or copies has to be one whose change builds the VM again."""
    text = (ROOT / "vm/build.py").read_text()
    names = re.findall(r'ROOT / f?"([^"]+)"', text)
    assert "dji/wrapper.c" in names, names
    for name in names:
        for file in ROOT.glob(re.sub(r"{\w+}", "*", name)):
            assert any(file in ROOT.glob(pattern) for pattern in recipes.ALL["vm"].ours), f"{file} is not in setup/recipes.py"
    print("ok   what builds it again")


def restless():
    """A picture that never stands still ends the check."""
    now = iter(range(1000))
    moving: Any = mock.Mock(picture=lambda _: next(now))
    with mock.patch.object(run.time, "monotonic", lambda: next(now)):
        try:
            run.still(moving)
            raise AssertionError("it stood still")
        except Failed as error:
            assert "did not stand still" in str(error), error
    print("ok   a picture that never stands still")


class Answers:
    """A shell on this computer, for which `top` is the VM's root."""

    def __init__(self, folder, top):
        self.folder, self.top, self.there = folder, top, True

    def ask(self, *words):
        line = re.sub(r"/(data|vendor)/tinkerglass", rf"{self.top}\g<0>", words[-1])
        done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, check=True)
        return done.stdout.replace(str(self.top), "").strip() if self.there else ""


def outside(work):
    top, run, platform = work / "vm", work / "run", work / "platform"
    data, vendor = top / "data/tinkerglass", top / "vendor/tinkerglass"
    for folder in (data / "run", data / "state", data / "log", vendor / "v1", platform / "out", platform / "contract", run):
        folder.mkdir(parents=True)
    known = Answers(run, top)
    seen = mods.Outside(known)
    (run / "goggles.json").write_text(json.dumps({"ui": "vm", "root": str(seen.top)}))
    goggles = Seen(run)
    (platform / "out/tinkerglass-1-dji.zip").touch()
    (platform / "out/bundle.json").write_text(f'{{"sha256": "{"a" * 64}"}}')
    (platform / "contract/device.json").write_text('{"limits": {"boot_attempts_max": 2}}')
    with mock.patch.object(mods, "PLATFORM", platform):
        assert seen.look() and goggles.session() == {}
        assert seen.first()[:2] == ["dev", "push"]
        (vendor / "v1/index").write_text(f"version 1\nfile x {'a' * 64}\n")
        (vendor / "current").symlink_to("v1")
        assert seen.look() and seen.first() == ["start"]
        (data / "state/armed").touch()
        assert seen.look() and seen.first() == [], "it starts by itself"
        (data / "state/attempts").write_text("2\n")
        assert seen.look() and seen.first() == ["start"], "that is paused after two starts that failed"
    (work / "tgd").symlink_to("/bin/sleep")
    with subprocess.Popen([work / "tgd", "60"]) as tgd:
        (data / "run/session").write_text(f"mode=start tgd={tgd.pid} ui=7 healthy=1\n")
        (data / "run/health").write_text("pid=7 loaded=2 expected=2 frames=3 t=30\n")
        (data / "log/tinkerglass.log").write_text("one\ntwo\n")
        assert seen.look() and goggles.healthy() and goggles.running() and goggles.log() == "one\ntwo\n"
        tgd.kill()
    known.there = False
    assert not seen.look() and goggles.healthy(), "no answer says nothing"
    known.there = True
    assert seen.look() and goggles.session() == {}, "the session's file is of a tgd that is gone"
    (vendor / "current").unlink()
    assert seen.look() and not goggles.read("/vendor/tinkerglass/current/index")
    print("ok   TinkerGlass, seen from outside")


def main():
    with tempfile.TemporaryDirectory(prefix="tgemu-vm-") as name:
        work = pathlib.Path(name)
        first_files(work / "files")
        buttons()
        built_again()
        restless()
        outside(work / "outside")
        (work / "kernel").mkdir()
        kernel(work / "kernel")
        with (
            mock.patch.object(firmware, "adb", lambda: str(work / "adb")),
            mock.patch.object(firmware, "folder", lambda: work / "copy"),
        ):
            copying(work)
    print("all good")


if __name__ == "__main__":
    main()
