# SPDX-License-Identifier: AGPL-3.0-or-later
"""Builds the goggles' mod platform for this PC into build/rig (--rig NAME: build/rig-NAME): the bundle with the platform's own `tg dev
build`, and what stands in for DJI (ui/).

The bundle is a real one, made, checked, hashed and packed by the platform's code. Only the compiler under it is another (goggles/ndk): it
makes x86-64 code of the same sources, the goggles' own code paths and not the -DTG_HOST ones of the tests.
"""

import json
import os
import pathlib
import shutil
import subprocess

from chain.paths import BIN, BUILD, ROOT
from setup import fetch, mods, recipes, system
from setup.manifest import Source, source

NAME = os.environ.get("TGEMU_RIG", "")  # --rig NAME: another platform tree, built beside the default one
RIG = BUILD / (f"rig-{NAME}" if NAME else "rig")
PLATFORM = RIG / "platform"
CARELESS = RIG / "platform-careless"
BEFORE = RIG / "platform-before"  # Network as a mod, for goggles/uses.py: only beside a platform that has it in its core
SYSTEM = RIG / "system"
VERSION = "rig"
NO_SYNC = ("device/runtime/common/tgc.c", "device/runtime/tgd/install.c")
CHECKED = ("a", "b", "c")  # three that follow each other, for goggles/checks.py


def tree(platform, to=PLATFORM, for_goggles=False):
    """The platform's tree to build in, with its mods (setup/mods.py).
    for_goggles: as it is, for ARM."""
    fetch.copy(platform, to)
    manager = json.loads((to / "package.json").read_text())["packageManager"].partition("+")[0]
    brought = mods.bring(to)
    for there, make in brought.values():
        if (there / "pnpm-lock.yaml").exists():
            recipes.run("npx", "-y", manager, "install", "--frozen-lockfile", "--ignore-scripts", "--ignore-workspace", cwd=there)
        if make:
            recipes.run("node", make, cwd=there)
    if not for_goggles:
        fetch.patch(to, ROOT / "patches/goggles-x86.patch")
        if "analog" not in brought or brought["analog"][0].parent.name == "mods-external":
            shutil.rmtree(to / "mods/analog", ignore_errors=True)
    if not for_goggles and "analog" in brought:
        analog = brought["analog"][0]
        # upstream's tree has no iqcap; its service is another one than the fork's
        which = "analog" if (analog / "view/iqcap.c").exists() else "analog-upstream"
        fetch.patch(analog, ROOT / f"patches/{which}-x86.patch")
        # x86: the radio is the made-up air, not a Sparrow2 hook; the viewer, scanner and audience keep the mod's own radio calls.
        shutil.copy(ROOT / "analog/native/radio_emu.c", analog / "view/radio.c")
        for name in ("air.c", "air.h", "sender.c", "sender.h", "walls.c", "walls.h", "noise.h"):
            shutil.copy(ROOT / "analog/native" / name, analog / name)
        (analog / "camera").mkdir(exist_ok=True)
        for name in ("field.h", "geo.h", "geo.c", "world.c", "world.h"):
            shutil.copy(ROOT / "camera" / name, analog / "camera" / name)
    recipes.run("npx", "-y", manager, "install", "--frozen-lockfile", "--reporter=append-only", cwd=to)
    git = ["git", "-C", to, "-c", "user.name=tgemu", "-c", "user.email=tgemu@localhost"]
    for words in (
        ["init", "-q"],
        ["add", "-A", "-f", "--", ".", ":!node_modules"],
        ["commit", "-q", "-m", "tgemu"],
    ):  # `tg` asks git what its tree is
        recipes.run(*git, *words)


def ndk():
    folder = RIG / "ndk"
    tools = folder / "toolchains/llvm/prebuilt/linux-x86_64/bin"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(ROOT / "goggles/ndk", tools)
    subprocess.run(
        ["clang", "-O2", "-fPIC", "-Wall", "-Wextra", "-isystem", tools / "include", "-c", tools / "compat.c", "-o", tools / "compat.o"],
        check=True,
    )
    for name, real in (
        ("llvm-strip", "strip"),
        ("ld.lld", "ld.lld"),
        ("llvm-objcopy", system.program("llvm-objcopy")),
    ):
        (tools / name).symlink_to(shutil.which(real) or real)
    (folder / "source.properties").write_text("Pkg.Desc = tgemu\n")
    return folder


def bundle(version=VERSION, tree=PLATFORM):
    """A bundle as `tg dev build` makes it, with every mod. The version tells two builds of one tree apart. Those of the checks have the
    mod rigtest too, and each its own boot.rc."""
    extra, rc = tree / "mods/rigtest", tree / "device/runtime/boot/boot.rc"
    shutil.rmtree(extra, ignore_errors=True)
    recipes.run("git", "-C", tree, "checkout", "-q", "--", rc)
    if version in CHECKED:
        shutil.copytree(ROOT / "goggles/mods/rigtest", extra)
        rc.write_text(rc.read_text() + f"\n# {version}\n")
    env = {**os.environ, "ANDROID_NDK_HOME": str(RIG / "ndk"), "TG_VERSION_SUFFIX": version, "NODE_COMPILE_CACHE": str(RIG / "node-cache")}
    recipes.run("node", "bin/tg.js", "dev", "build", "--experimental", cwd=tree, env=env)
    made = max((tree / "out").glob(f"tinkerglass-*{version}.zip"), key=lambda p: p.stat().st_mtime)
    shutil.copy(made, RIG / f"bundle-{version}.zip")


def releases():
    """What a user gets: the platform without mods (two versions), and mods as ZIPs of their own. sounds has an update, and rigtest one
    that crashes in its start."""
    out, work = RIG / "release", RIG / "pack"
    for folder in (out, work):
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
    env = {**os.environ, "ANDROID_NDK_HOME": str(RIG / "ndk"), "NODE_COMPILE_CACHE": str(RIG / "node-cache")}

    def tg(*words, tree=PLATFORM, **more):
        recipes.run("node", "bin/tg.js", "dev", *words, cwd=tree, env={**env, **more})

    for version in ("a", "b"):
        tg("build", "--core-only", "--out", work / version, TG_VERSION_SUFFIX=version)
        shutil.move(next((work / version).glob("*.zip")), out / f"platform-{version}.zip")
    for name, mod, version in (
        ("sounds-old", mods.folder(PLATFORM, "sounds"), None),
        ("sounds-new", mods.folder(PLATFORM, "sounds"), "9.0.0"),
        ("qol", mods.folder(PLATFORM, "qol"), None),
        ("rigtest", ROOT / "goggles/mods/rigtest", None),
        ("rigtest-bad", ROOT / "goggles/mods/rigtest", "9.0.0"),
    ):
        folder = work / name
        shutil.copytree(mod, folder, ignore=shutil.ignore_patterns(".git"))
        manifest = json.loads((folder / "mod.json").read_text())
        manifest["version"] = version or manifest["version"]
        if name == "rigtest-bad":
            manifest["build"]["preload"]["cflags"] = ["-DBAD"]
        (folder / "mod.json").write_text(json.dumps(manifest))
        tg("pack", "--dir", folder)
        # by its name: for a mod of two of DJI's goggles there is one for each, written at the same time
        shutil.copy(PLATFORM / "out/tinkerglass-mod.zip", out / f"{name}.zip")
    if mods.network_in_core(PLATFORM):  # by the TinkerGlass before, as it was released: it has the Network mod's path built in
        cast = mods.folder(PLATFORM, "screencast")
        tg("panel", f"--dir={cast}", tree=BEFORE)
        tg("pack", f"--dir={cast}", f"--panel={BEFORE / 'out/panels/screencast'}", tree=BEFORE)
        shutil.copy(BEFORE / "out/tinkerglass-mod.zip", out / "screencast.zip")
    shutil.rmtree(work)


def site():
    """The platform's web app as it is published, with the bundle of this build: into build/rig/site, for the page of `./tgemu goggles`."""
    env = {**os.environ, "ANDROID_NDK_HOME": str(RIG / "ndk"), "NODE_COMPILE_CACHE": str(RIG / "node-cache")}
    # without mods in its tree the platform's app takes a bundle without mods only
    what = [f"--bundle={RIG}/release/platform-a.zip"] if mods.network_in_core(PLATFORM) else []
    what = what or ["--full-bundle", f"--bundle={RIG}/bundle-{VERSION}.zip"]
    recipes.run("node", "bin/tg.js", "web", "--build", *what, cwd=PLATFORM, env=env)
    shutil.rmtree(RIG / "site", ignore_errors=True)
    shutil.copytree(PLATFORM / "host/web/build", RIG / "site")


def careless():
    """A platform that never syncs, to see whether the power cuts notice. In a copy: `tg` puts the control server of its own tree on the
    goggles, so one tree must never have been both."""
    shutil.rmtree(CARELESS, ignore_errors=True)
    recipes.run("cp", "-a", "--reflink=auto", PLATFORM, CARELESS)
    for name in NO_SYNC:
        above, line, below = (CARELESS / name).read_text().rpartition("#include")
        end = below.index("\n")
        never = "\n#define fsync(fd) ((void)(fd), 0)\n#define sync() ((void)0)"
        (CARELESS / name).write_text(above + line + below[:end] + never + below[end:])
    bundle("careless", CARELESS)


def stand_ins():
    """DJI's programs and libraries, by ours (ui/), and the small tools of the goggles' shell."""
    from setup.recipes import native

    names = "duml_hal duml_vcodec duml_frwk app_util sysmode_util ew_gls mdcclient mdcbuffer shim nochown dji_glasses wifi_card panel flash"
    native(*names.split())
    shutil.rmtree(SYSTEM, ignore_errors=True)
    shutil.copytree(BUILD / "native/system", SYSTEM)
    binary = SYSTEM / "bin"
    (SYSTEM / "xbin").mkdir()
    (SYSTEM / "xbin/busybox").symlink_to(shutil.which("busybox") or "/usr/bin/busybox")
    shutil.copy(BIN / "wifi_card", binary / "hostapd")
    for name in ("hostapd_cli", "wpa_supplicant", "wpa_cli", "iw"):
        (binary / name).symlink_to("hostapd")
    (binary / "ip").symlink_to("/usr/sbin/ip")
    (binary / "dnsmasq").symlink_to("/usr/sbin/dnsmasq")
    shutil.copy(shutil.which("ffmpeg") or "ffmpeg", binary / "ffmpeg")  # behind vcodec.c
    for tool in (ROOT / "goggles/system").iterdir():
        shutil.copy(tool, binary / tool.name)
    (SYSTEM / "build.prop").write_text(
        "ro.build.id=PD1A.180720.031\n"
        "ro.build.display.id=e3t_zv902-userdebug 9 PD1A.180720.031 38460 test-keys\n"
        "ro.build.version.incremental=38460\n"
        "ro.build.version.sdk=28\n"
        "ro.build.version.release=9\n"
        "ro.product.name=e3t_zv902\n"
        "ro.product.device=e3t_zv902\n"
        "ro.product.manufacturer=DJI\n"
    )
    (binary / "sh").symlink_to("/usr/bin/bash")
    shutil.copy(PLATFORM / "contract/firmware.json", SYSTEM / "firmware.json")
    (SYSTEM / "etc/extern_bitmap").mkdir(parents=True)
    recipes.run(BIN / "panel", "--home", SYSTEM / "etc/extern_bitmap/background_disconnect.jpg")
    shutil.copytree(PLATFORM / "device/lib/ui/font", SYSTEM / "fonts/standin")
    for size in ("small", "body"):  # the pinned platform's own; upstream has one family only
        other = SYSTEM / f"fonts/standin/humanist-{size}.tgf"
        if not other.exists():
            shutil.copy(SYSTEM / f"fonts/standin/{size}.tgf", other)


def of(words):
    """CHECKOUT, as it lies there, or CHECKOUT@COMMIT, as a source."""
    path, _, commit = words.partition("@")
    return Source("platform", "", commit, "", pathlib.Path(path).expanduser().resolve())


def build(what="all", platform=None):
    """what: all, or one of the steps again. platform: another one than sources.toml has, with --rig NAME."""
    steps = {"standins": stand_ins, "releases": releases, "site": site, "careless": careless}
    if what != "all":
        steps[what]()
        return 0
    tree(platform or source("platform"))
    ndk()
    for version in (*CHECKED, VERSION):
        bundle(version)
    if mods.network_in_core(PLATFORM):
        tree(source("platform_before"), BEFORE)
        bundle("before", BEFORE)
    releases()
    site()
    stand_ins()
    from goggles import checks
    from goggles.machine import new_folder

    checks.prepare(new_folder("images"))
    return 0
