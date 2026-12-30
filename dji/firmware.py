# SPDX-License-Identifier: AGPL-3.0-or-later
"""The firmware of your own Goggles 3: where it lies, and `./tgemu dji --copy-firmware`, which copies it from them.

Copying only reads: the goggles run getprop, tar to standard output, find, readlink, stat and sha256sum. /system and /vendor are copied,
without /vendor/tinkerglass; nothing of /data, /cache or /blackbox.
"""

import base64
import os
import pathlib
import shutil
import stat
import subprocess

from chain.paths import WORK, local
from setup.fetch import checksum
from setup.manifest import Missing

VERSION, BUILD = "01.00.1600", "38460"  # the only one that the shims know
ROOTS = {"/system": "sysroot", "/vendor": "vendor-root"}
OURS = "/vendor/tinkerglass"
COPY = "copy it from your own Goggles 3: ./tgemu dji --copy-firmware"
LIST = r"""
find /system /vendor 2>/dev/null | while IFS= read -r p; do
  case "$p" in /vendor/tinkerglass|/vendor/tinkerglass/*) continue;; esac
  if [ -L "$p" ]; then echo "L|0|$(readlink "$p")|$p"
  elif [ -f "$p" ]; then
    if sum=$(sha256sum "$p" 2>/dev/null); then echo "F|$(stat -c %s "$p")|${sum%% *}|$p"; else echo "U|0|unreadable|$p"; fi
  elif [ -d "$p" ]; then echo "D|0|-|$p"
  else echo "O|0|neither file, folder nor link|$p"; fi
done
"""


def folder():
    return pathlib.Path(local().get("dji", {}).get("firmware") or WORK / "firmware/1600").expanduser()


def found():
    """The folder with the firmware, once it is there and the right one."""
    here = folder()
    if not (here / "sysroot/bin/dji_glasses").is_file():
        raise Missing(f"no DJI firmware in {here}; {COPY}")
    lines = (here / "sysroot/build.prop").read_text(errors="replace").splitlines()
    build = next((line.partition("=")[2].strip() for line in lines if line.startswith("ro.build.version.incremental=")), "unknown")
    if build != BUILD:
        raise Missing(f"{here} has build {build}; only firmware {VERSION} (build {BUILD}) runs here; {COPY}")
    return here


def adb():
    program = local().get("dji", {}).get("adb") or shutil.which("adb")
    if not program:
        raise Missing('no adb: install it (Ubuntu: adb, Fedora: android-tools), or name one in local.toml:\n\n    [dji]\n    adb = "PATH"')
    return str(pathlib.Path(program).expanduser())


def ask(program, *words, seconds=60):
    done = subprocess.run([program, *words], capture_output=True, text=True, errors="replace", timeout=seconds, check=False)
    if done.returncode:
        raise Missing(
            f"adb {words[0]} failed: {(done.stderr or done.stdout).strip()[-600:]}\nThe goggles need ADB as root: `tg adb` gives it."
        )
    return done.stdout


def on_goggles(program):
    """{path: (kind, size, SHA-256 or target)} of all that is copied, each file read and hashed on the goggles."""
    script = base64.b64encode(LIST.encode()).decode()
    lines = ask(program, "exec-out", "nice", "-n", "19", "sh", "-c", f"echo {script} | base64 -d | sh", seconds=1800).splitlines()
    rows = [line.split("|", 3) for line in lines]
    return {row[3]: tuple(row[:3]) for row in rows if len(row) == 4 and row[0] in "LFUDO"}


def in_copy(top):
    """The same of a copy."""
    out = {}
    for root, name in ROOTS.items():
        for path in (top / name, *(top / name).rglob("*")):
            inside = root + str(path).removeprefix(str(top / name))
            if inside == OURS or inside.startswith(f"{OURS}/"):
                continue
            if path.is_symlink():
                out[inside] = ("L", "0", os.readlink(path))
            elif path.is_file():
                out[inside] = ("F", str(path.stat().st_size), checksum(path))
            else:
                out[inside] = ("D", "0", "-")
    return out


def differences(program, top):
    """What is not the same on the goggles and in the copy, after saying it."""
    print("comparing every file with the goggles", flush=True)
    there, here = on_goggles(program), in_copy(top)
    if not there:
        raise Missing("the goggles gave no list of their files; they need ADB as root: `tg adb` gives it.")
    wrong = [path for path in sorted(there.keys() | here.keys()) if there.get(path) != here.get(path)]
    for path in wrong[:50]:
        print(f"  {path}: on the goggles {there.get(path, 'missing')}, in the copy {here.get(path, 'missing')}")
    print(f"{len(there)} files, folders and links, {len(wrong)} differences")
    return wrong


def change_mode(top, change):
    for path in (top, *top.rglob("*")):
        if not path.is_symlink():
            path.chmod(change(stat.S_IMODE(path.stat().st_mode)))


def writable(top):
    """A tree copied from a read-only one."""
    for at, folders, files in os.walk(top):
        os.chmod(at, stat.S_IMODE(os.stat(at).st_mode) | 0o700)
        for name in files:
            if not os.path.islink(file := os.path.join(at, name)):
                os.chmod(file, stat.S_IMODE(os.stat(file).st_mode) | 0o200)
        for name in folders:
            if not os.path.islink(one := os.path.join(at, name)):
                os.chmod(one, stat.S_IMODE(os.stat(one).st_mode) | 0o700)


def remove(top):
    if top.exists():
        writable(top)
        shutil.rmtree(top)


def fetch_root(program, root, to):
    to.mkdir(parents=True)
    skip = [f"--exclude=./{OURS.removeprefix(root + '/')}"] if OURS.startswith(root) else []
    pack = subprocess.Popen([program, "exec-out", "tar", "-c", "-C", root, ".", *skip], stdout=subprocess.PIPE)
    done = subprocess.run(["tar", "-xf", "-", "-C", to], stdin=pack.stdout, check=False)
    if pack.wait() or done.returncode:
        raise Missing(f"copying {root} failed; is the cable still in?")


def copy(again=False):
    """Copies the firmware from the connected goggles, or compares a copy that is there with them. again: replaces it."""
    program, to = adb(), folder()
    build = ask(program, "shell", "getprop", "ro.build.version.incremental").strip()
    if build != BUILD:
        raise Missing(f"these goggles have build {build or 'unknown'}, not {VERSION} (build {BUILD}). Nothing was copied.")
    if to.exists() and not again:
        print(f"{to} is there already (--force copies again)")
        return 1 if differences(program, to) else 0
    part = to.with_name(to.name + ".part")
    remove(part)
    for root, name in ROOTS.items():
        print(f"copying {root}", flush=True)
        fetch_root(program, root, part / name)
    if differences(program, part):
        print(f"not used; it stays in {part}")
        return 1
    remove(to)
    part.rename(to)
    change_mode(to, lambda mode: mode & ~0o222)
    print(f"{to}: firmware {VERSION}")
    return 0
