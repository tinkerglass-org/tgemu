# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where everything is. What is fetched, built or recorded lies in one work folder: `work/` here, unless local.toml or TGEMU_WORK names
another."""

import os
import pathlib
import tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOCAL = ROOT / "local.toml"


def local():
    """What this computer sets for itself: see local.example.toml."""
    return tomllib.loads(LOCAL.read_text()) if LOCAL.exists() else {}


WORK = pathlib.Path(os.environ.get("TGEMU_WORK") or local().get("work") or ROOT / "work").expanduser()
if not WORK.is_absolute():
    WORK = ROOT / WORK
SOURCES, BUILD, RUNS, TOOLS = (WORK / name for name in ("sources", "build", "runs", "tools"))
BIN = BUILD / "native/bin"
PLATFORM = BUILD / "sources/platform"  # the goggles' mod platform, as our own C is built with it

# Every program that we start finds the pinned node, ffmpeg and browser of ./tgemu setup before the computer's own, and also what some
# distributions keep out of a user's PATH: tc, chroot, dnsmasq.
searched = [str(TOOLS / "bin"), str(TOOLS / "node/bin"), *os.environ["PATH"].split(os.pathsep), "/usr/sbin", "/sbin"]
os.environ["PATH"] = os.pathsep.join(dict.fromkeys(searched))
os.environ.setdefault("TGEMU_PLATFORM", str(PLATFORM))  # for apps/*.mjs
