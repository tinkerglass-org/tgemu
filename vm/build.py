# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds what the VM needs besides DJI's firmware: our programs in it, and the first files, which DJI's own are added to at each start."""

import gzip
import os
import shutil
import stat

from chain.paths import BUILD, ROOT
from dji.build import compiler, static
from setup import recipes
from setup.fetch import download
from setup.manifest import tool

HERE = BUILD / "vm"
OURS = HERE / "ours"  # /tgemu in the VM
KERNEL = HERE / "kernel.gz"
PRELOAD = OURS / "lib/loader.so"  # a folder with the name of TinkerGlass's loader, which then does not take them for mods
SHIMS = ("prio", "ion", "media", "display")  # of dji/shim: prio for all of DJI's programs, the others for the UI
SELINUX_AT, SELINUX_WORD = 0x17E6888, 0x01000100  # as in goggles/init.py
MODULES = ("virtio_mmio", "virtio_blk", "failover", "net_failover", "virtio_net")
FOLDERS = ("proc", "sys", "dev", "system", "vendor", "data", "cache", "blackbox", "cali", "factory_data", "mnt")
FSTAB = "".join(f"/dev/block/by-name/{name} /{name} ext4 ro wait\n" for name in ("system", "vendor"))


def build():
    clang, _ = compiler()
    shutil.rmtree(OURS, ignore_errors=True)
    PRELOAD.mkdir(parents=True)
    for name in ("first", "keys"):
        static(clang, OURS / name, ROOT / f"vm/guest/{name}.c")
    static(clang, OURS / "launcher", ROOT / "dji/wrapper.c")
    (OURS / "dji_glasses").touch()  # the UI itself is mounted over it (vm/guest/tgemu.rc)
    (OURS / "bootmode").write_text("0\n")  # a normal start (vm/guest/kernel.c)
    (OURS / "selinux").write_text(f"{SELINUX_AT} {SELINUX_WORD}\n")  # vm/guest/first.c
    for file in (ROOT / "vm/guest/kernel.c", *(ROOT / f"dji/shim/{name}.c" for name in SHIMS)):
        recipes.run(clang, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-o", PRELOAD / f"{file.stem}.so", file)
    shutil.copy(ROOT / "vm/guest/tgemu.rc", OURS)
    for name, to in (("kernel", KERNEL), *((name, OURS) for name in MODULES)):
        wanted = tool(f"vm-{name}")
        shutil.copy(download(wanted.url, wanted.sha256), to)


def entry(name, mode, data=b""):
    """One file of a cpio archive (newc), of root."""
    path = name.encode() + b"\0"
    links = 2 if stat.S_ISDIR(mode) else 1
    head = b"070701" + b"".join(b"%08X" % n for n in (0, mode, 0, 0, links, 0, len(data), 0, 0, 0, 0, len(path), 0)) + path
    return head + b"\0" * (-len(head) % 4) + data + b"\0" * (-len(data) % 4)


def first_files(rootfs, to):
    """The archive that the kernel unpacks as its first root: DJI's boot files, with ours in /tgemu."""
    out = [entry(name, stat.S_IFDIR | 0o755) for name in FOLDERS]
    for top, inside in ((rootfs, ""), (OURS, "tgemu")):
        for file in sorted((top, *top.rglob("*"))):
            name = "/".join(part for part in (inside, str(file.relative_to(top))) if part and part != ".")
            if not name or name in FOLDERS or name.startswith("file_fstab") or file.suffix == ".tar":
                continue
            mode = file.lstat().st_mode & ~0o022  # init reads no file that others may write
            if file.is_symlink():
                out.append(entry(name, mode, os.readlink(file).encode()))
            else:
                data = b"" if file.is_dir() else file.read_bytes()
                out.append(entry(name, mode, data + b"\nimport /tgemu/tgemu.rc\n" if name == "init.rc" else data))
    out += [entry(f"file_fstab_{slot}", stat.S_IFREG | 0o644, FSTAB.encode()) for slot in "ab"]
    to.write_bytes(gzip.compress(b"".join(out) + entry("TRAILER!!!", 0), 1))
