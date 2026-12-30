# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds what goes into DJI's firmware, with Android's own compiler: the shims, and the platform with its mods as for real goggles.

Needs no file of DJI's.
"""

import os
import shutil
import struct

from chain.paths import BUILD, ROOT
from dji.firmware import VERSION
from goggles.build import tree
from setup import fetch, recipes
from setup.manifest import source

HERE = BUILD / "dji"
SHIMS, STAGE, PLATFORM = HERE / "shims", HERE / "stage", HERE / "platform"
PT_TLS = 7


def shims(clang):
    shutil.rmtree(SHIMS, ignore_errors=True)
    SHIMS.mkdir(parents=True)
    for file in sorted((ROOT / "dji/shim").glob("*.c")):
        recipes.run(clang, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-o", SHIMS / f"{file.stem}.so", file, "-lm")


def static(clang, out, file):
    """A static program."""
    recipes.run(clang, "-Os", "-s", "-static", "-Wall", "-Wextra", "-o", out, file)
    data = bytearray(out.read_bytes())
    at, (size, count) = struct.unpack_from("<Q", data, 0x20)[0], struct.unpack_from("<HH", data, 0x36)
    for header in range(at, at + size * count, size):
        if struct.unpack_from("<I", data, header)[0] == PT_TLS:
            struct.pack_into("<Q", data, header + 0x30, 64)  # Android wants this alignment, lld gives 8 to a program without such variables
    out.write_bytes(data)


def launcher(clang):
    """dji/wrapper.c and dji/services.c. Static: in a dynamic one the platform's loader would start every module, and once more
    in the UI after it."""
    for name, file in (("launcher", "dji/wrapper.c"), ("services", "dji/services.c")):
        static(clang, HERE / name, ROOT / file)


def compiler():
    """Android's own, and the folder of its kit."""
    ndk = fetch.unpacked("ndk")
    return ndk / "toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android28-clang", ndk


def build():
    clang, ndk = compiler()
    shims(clang)
    launcher(clang)
    recipes.run("cc", "-O2", "-Wall", "-Wextra", ROOT / "dji/video.c", "-ljpeg", "-o", HERE / "video")
    tree(source("platform"), PLATFORM, for_goggles=True)
    for name in ("homehud", "txscreen"):
        mod = source(name)
        if mod.there:
            fetch.copy(mod, PLATFORM / "mods-external" / name)
    env = {**os.environ, "ANDROID_NDK_HOME": str(ndk), "TG_VERSION_SUFFIX": "dji", "NODE_COMPILE_CACHE": str(HERE / "node-cache")}
    recipes.run("node", "bin/tg.js", "dev", "build", "--experimental", cwd=PLATFORM, env=env)
    (bundle,) = (PLATFORM / "out").glob("tinkerglass-*dji.zip")
    shutil.rmtree(STAGE, ignore_errors=True)
    recipes.run("node", "--import", "tsx", ROOT / "dji/stage.mts", PLATFORM, bundle, VERSION, STAGE, cwd=PLATFORM)
