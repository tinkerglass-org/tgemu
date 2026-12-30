# SPDX-License-Identifier: AGPL-3.0-or-later
"""The firmware of your own Goggles 3 as the VM needs it, and `./tgemu vm --copy-firmware`, which copies it from them.

That is the partitions `system` and `vendor` as they lie in the flash, with the SELinux labels without which init starts no service, and
the files of the boot image. Copying only reads: the goggles run getprop, cat, sha256sum and tar to standard output.
"""

import pathlib
import shutil
import subprocess

from chain.paths import WORK, local
from dji.firmware import BUILD, VERSION, adb, ask
from setup.fetch import checksum
from setup.manifest import Missing

NEEDED = ("system.img", "vendor.img", "rootfs/init", "rootfs/init.rc")
BOOT = "cd / && tar -c $(find . -maxdepth 1 -type f) sbin res odm oem"


def folder():
    return pathlib.Path(local().get("vm", {}).get("firmware") or WORK / f"firmware/{VERSION[-4:]}-vm").expanduser()


def found():
    here = folder()
    if lacks := [name for name in NEEDED if not (here / name).is_file()]:
        raise Missing(f"{here} has no {', '.join(lacks)}; copy it from your own Goggles 3: ./tgemu vm --copy-firmware")
    return here


def partition(program, name, to):
    """What is mounted there, whole. It is mounted read-only, so it does not change on the way."""
    mounts = [line.split() for line in ask(program, "exec-out", "cat", "/proc/mounts").splitlines()]
    device, rights = next(((row[0], row[3].split(",")) for row in mounts if row[1] == f"/{name}"), (None, []))
    if not device or "ro" not in rights:
        raise Missing(f"/{name} is not mounted read-only on these goggles; restart them")
    print(f"copying /{name}", flush=True)
    with open(to, "wb") as out:
        done = subprocess.run([program, "exec-out", "cat", device], stdout=out, check=False)
    there = ask(program, "exec-out", "sha256sum", device, seconds=300).split()[0]
    if done.returncode or checksum(to) != there:
        raise Missing(f"the copy of /{name} is not what the goggles have; is the cable still in? ADB has to be root.")


def copy(again=False):
    program, to = adb(), folder()
    if to.exists() and not again:
        raise Missing(f"{to} is there already (--force copies again)")
    build = ask(program, "shell", "getprop", "ro.build.version.incremental").strip()
    if build != BUILD:
        raise Missing(f"these goggles have build {build or 'unknown'}, not {VERSION} (build {BUILD}). Nothing was copied.")
    part = to.with_name(to.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    (part / "rootfs").mkdir(parents=True)
    for name in ("system", "vendor"):
        partition(program, name, part / f"{name}.img")
    print("copying the files of the boot image", flush=True)
    pack = subprocess.Popen([program, "exec-out", BOOT], stdout=subprocess.PIPE)
    done = subprocess.run(["tar", "-xf", "-", "-C", part / "rootfs"], stdin=pack.stdout, check=False)
    if pack.wait() or done.returncode or not (part / "rootfs/init").exists():
        raise Missing("copying them failed; is the cable still in?")
    shutil.rmtree(to, ignore_errors=True)
    part.rename(to)
    print(f"{to}: firmware {VERSION}")
    return 0
