# SPDX-License-Identifier: AGPL-3.0-or-later
"""How each part is built. A part is built again when one of its sources, or one of our files that go into it, is another one."""

import dataclasses
import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable

from chain.paths import BIN, BUILD, ROOT
from setup import fetch, mods, system
from setup.manifest import Missing, source

making = []  # the part that is being built
JOBS = os.environ.get("TGEMU_JOBS") or str(min(16, len(os.sched_getaffinity(0))))
NICE = ["nice", "-n", "19"]
BETAFLIGHT_PATCHES = [ROOT / f"patches/betaflight-{name}.patch" for name in ("crsf", "sats", "late")]
# folder in build/: the firmware's own options. The first is told its attitude, the second works it out from the sensors
BETAFLIGHT = {"betaflight": "SITL_ATTITUDE_DIRECT ENABLE_GAZEBO_BRIDGE=0", "betaflight-quad": "SITL_HARNESS_FRAMES"}


def run(*words, **more):
    """One step of a build. What it says goes into the part's log, of which only the end is shown when it fails."""
    if not making:
        subprocess.run([*NICE, *map(str, words)], check=True, **more)
        return
    with log_of(making[-1]).open("ab") as log:
        done = subprocess.run([*NICE, *map(str, words)], check=False, stdout=log, stderr=log, **more)
    if done.returncode:
        end = "\n".join(log_of(making[-1]).read_text(errors="replace").splitlines()[-30:])
        raise Missing(f"{end}\n\n{making[-1]} did not build (all of it: {log_of(making[-1])}). ./tgemu setup goes on from here.")


def elrs():
    """ExpressLRS's transmitter and receiver, by TXSIM's own build script, which finds in its work folder what it would fetch."""
    script, work = fetch.checkout(source("txsim")) / "elrs/build.sh", BUILD / "txsim"
    for folder, name in (("ExpressLRS", "expresslrs"), ("mavlink", "mavlink"), ("ArduinoJson", "arduinojson")):
        one = source(name)
        fetch.copy(one, work / folder)
        (work / folder / f".ok-{one.version}").touch()  # the script's own mark for "fetched"
    cache = str(BUILD / "zig-cache")
    env = {
        "ELRS_WORK": str(work),
        "ZIG_BIN": f"{sys.executable} -m ziglang",
        "ZIG_GLOBAL_CACHE_DIR": cache,
        "ZIG_LOCAL_CACHE_DIR": cache,
        "JOBS": JOBS,
    }
    run("bash", script, env={**os.environ, **env})


def betaflight():
    for name, options in BETAFLIGHT.items():
        work = fetch.copy(source("betaflight"), BUILD / name)
        for file in BETAFLIGHT_PATCHES:
            fetch.patch(work, file)
        # without a .git its submodules cannot be fetched; SITL needs none of them
        run("make", "-s", "-j", JOBS, "TARGET=SITL", "AUTOHYDRATE_STAMPS=", f"OPTIONS={options}", cwd=work)


def in_venv():
    """The environment with our own CMake and Ninja in PATH: the computer need not have any."""
    return {**os.environ, "PATH": f"{sysconfig.get_path('scripts')}{os.pathsep}{os.environ['PATH']}"}


def native(*targets):
    """Our own C with CMake, around whichever sources of others are there."""
    has = {"PLATFORM": "platform", "ANALOG": "analog"}
    where = [f"-DTGEMU_{word}={BUILD / 'sources' / name if (BUILD / 'sources' / name).exists() else ''}" for word, name in has.items()]
    env = in_venv()
    run("cmake", "--preset", "default", "-B", BUILD / "native", *where, "--log-level=WARNING", cwd=ROOT, env=env)
    run("cmake", "--build", BUILD / "native", "-j", JOBS, "--target", *targets, cwd=ROOT, env=env)


def copied(*names):
    """The sources that our C is built with, side by side in build/sources."""
    for name in names:
        tree = fetch.copy(source(name), BUILD / "sources" / name)
        if name == "platform" and mods.network_in_core(tree):
            mods.bring(tree, ("pcdisplay",))


def camera():
    native("camera", "flash", "panel")


def apps():
    copied("platform")
    names = "network tinkerglass_hub hub_clock dnsmasq_wrap wifi_card nochown duml_hal duml_vcodec panel"
    native(*names.split(), *([] if mods.network_in_core(BUILD / "sources/platform") else ["network_portal", "screencast_bridge"]))
    run("bash", BUILD / "sources/platform/mods/pcdisplay/bridge/build.sh", BIN / "apps")
    # its build looks for the platform three folders up
    tree = BUILD / "sources/pcdisplay"
    fetch.copy(source("pcdisplay"), tree / "mods/pcdisplay")
    (tree / "device").unlink(missing_ok=True)
    (tree / "device").symlink_to(BUILD / "sources/platform/device")
    run("bash", tree / "mods/pcdisplay/bridge/build.sh", BIN / "apps/pcdisplay")


def goggles():
    from goggles import build

    copied("platform")
    build.build()


def analog():
    copied("platform", "analog")
    native("analog_live", "analog_bench", "analog_scene")


def edgetx():
    """EdgeTX's simulator of the TX15, with parts/edgetx/tgemu_radio.cpp in place of its window."""
    work = fetch.copy(source("edgetx"), BUILD / "edgetx")
    fetch.submodules(source("edgetx"), work)
    fetch.patch(work, ROOT / "patches/edgetx.patch")
    shutil.copy(ROOT / "parts/edgetx/tgemu_radio.cpp", work / "radio/src/targets/simu")
    options = ("EdgeTX_SUPERBUILD=OFF", "NATIVE_BUILD=ON", "PCB=TX15", "CMAKE_BUILD_TYPE=Release", "DISABLE_COMPANION=ON")
    said = [f"-D{one}" for one in (*options, f"Python3_EXECUTABLE={sys.executable}")]
    # EdgeTX reads its headers with libclang, which needs a compiler's own ones beside them: clang's, so clang for all of it
    own = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True, check=True).stdout.strip()
    env = {**in_venv(), "CC": "clang", "CXX": "clang++", "CPATH": f"{own}/include"}
    run("cmake", "-S", work, "-B", work / "build", "-G", "Ninja", "-Wno-dev", *said, env=env)
    run("cmake", "--build", work / "build", "--target", "tgemu_radio", "-j", JOBS, env=env)


def dji():
    from dji import build

    build.build()


def vm():
    from vm import build

    build.build()


def replay():
    run("make", "-j", JOBS, "obj/blackbox_decode", cwd=fetch.copy(source("blackbox"), BUILD / "blackbox-tools"))


def board():
    """The ESP32 bridge firmware's own sources against parts/board/sim.c, with mbedtls built for the PC."""
    where = BUILD / "board"
    crypto = where / "mbedtls"
    env = in_venv()
    mbed = source("mbedtls")
    mbed_src = fetch.copy(mbed, where / "mbedtls-src")
    fetch.submodules(mbed, mbed_src)
    run(
        "cmake",
        "-S",
        mbed_src,
        "-B",
        crypto,
        "-G",
        "Ninja",
        "-DENABLE_PROGRAMS=OFF",
        "-DENABLE_TESTING=OFF",
        "-DUSE_SHARED_MBEDTLS_LIBRARY=OFF",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DMBEDTLS_FATAL_WARNINGS=OFF",
        f"-DCMAKE_ARCHIVE_OUTPUT_DIRECTORY={crypto / 'lib'}",
        env=env,
    )
    run("cmake", "--build", crypto, "--target", "mbedcrypto", "-j", JOBS, env=env)
    firmware = fetch.copy(source("board"), where / "firmware")
    sources = [ROOT / "parts/board/sim.c", firmware / "main/main.c", firmware / "main/net.c"]
    sources += [firmware / "main" / name for name in ("store.c", "updater.c", "sleep_link.c", "battery_link.c", "health.c", "power.c")]
    sources += sorted((firmware / "components/bridge").glob("*.c"))
    run(
        "gcc",
        "-O0",
        "-g",
        "-w",
        "-I",
        ROOT / "parts/board/inc",
        "-I",
        mbed_src / "include",
        "-I",
        firmware / "components/bridge/include",
        "-I",
        firmware / "main",
        "-o",
        where / "fw",
        *sources,
        crypto / "lib/libmbedcrypto.a",
    )


def browser():
    """Without its libraries, which every desktop has, setup goes on, and the tests that need it are left out."""
    if not (program := shutil.which("chromium") or shutil.which("google-chrome")):
        program = fetch.unpacked("browser") / "chrome-headless-shell"
        fetch.link("chromium", program)
    fonts = shutil.which("fc-list") and subprocess.run(["fc-list"], capture_output=True, check=False).stdout
    if not fonts or subprocess.run([program, "--version"], capture_output=True, check=False).returncode:
        print("It does not start here, so ./tgemu test leaves out what needs it. To have it:")
        print(f"    {system.how_to_install(system.FOR_BROWSER)}")
        return
    (BUILD / "browser").touch()


@dataclasses.dataclass(frozen=True)
class Part:
    build: Callable[[], None]
    why: str
    sources: tuple[str, ...] = ()
    ours: tuple[str, ...] = ()  # our files that go into it
    makes: str = ""  # under build/: there once it is built
    needs: tuple[str, ...] = ()  # parts before it
    asked: bool = False  # only built when it is named
    needed: dict[str, tuple[str, str]] = dataclasses.field(default_factory=dict)  # packages, besides system.NEEDED
    optional: tuple[str, ...] = ()  # sources whose presence changes the build, but are not needed for it

    def stamp(self):
        """Another value means: build it again."""
        seen = hashlib.sha256()
        for name in self.sources:
            seen.update(json.dumps([name, fetch.state(source(name))]).encode())
        for name in self.optional:
            one = source(name)
            if one.there:
                seen.update(json.dumps([name, fetch.state(one)]).encode())
        for pattern in self.ours:
            for file in sorted(ROOT.glob(pattern)):
                if file.is_file():
                    seen.update(str(file.relative_to(ROOT)).encode() + file.read_bytes())
        return seen.hexdigest()


C = ("CMakeLists.txt", "third_party/stb/*.h")
PARTS = {
    "elrs": Part(elrs, "ExpressLRS's own firmware", ("txsim", "expresslrs", "mavlink", "arduinojson"), makes="txsim/elrs-rx"),
    "betaflight": Part(
        betaflight,
        "Betaflight's own firmware, twice",
        ("betaflight",),
        ("patches/betaflight-*",),
        "betaflight-quad/obj/main/betaflight_SITL.elf",
    ),
    "camera": Part(
        camera, "the drone's camera", (), (*C, "camera/*", "goggles/CMakeLists.txt", "goggles/flash.c", "goggles/ui/*"), "native/bin/camera"
    ),
    "edgetx": Part(
        edgetx,
        "EdgeTX for the TX15",
        ("edgetx",),
        ("parts/edgetx/tgemu_radio.cpp", "patches/edgetx.patch"),
        "edgetx/build/tgemu_radio",
    ),
    "goggles": Part(
        goggles,
        "the goggles' mod platform with its mods, and what stands in for DJI's side",
        ("platform", "platform_before", "analog_released", *mods.RELEASED),  # local.toml can put another Analog in place of the platform's
        (
            *C,
            "setup/mods.py",
            "goggles/CMakeLists.txt",
            "goggles/build.py",
            "goggles/ndk/**/*",
            "goggles/system/*",
            "goggles/mods/**/*",
            "goggles/ui/*",
            "patches/goggles-*",
            "patches/analog-*",
            "analog/native/*",
            "camera/*",
        ),
        "rig/images/one.tar",
        ("camera",),
    ),
    "apps": Part(
        apps,
        "Screen Cast, Network and PC Display as plain programs",
        ("platform", "pcdisplay"),
        (*C, "setup/mods.py", "apps/*.c", "apps/CMakeLists.txt", "goggles/CMakeLists.txt", "goggles/ui/*", "camera/*"),
        "native/bin/apps/pcdisplay/pcdisplay_bridge_host",
    ),
    "analog": Part(
        analog,
        "the Analog mod's decoder",
        ("platform", "analog", "pcdisplay"),
        (*C, "setup/mods.py", "analog/CMakeLists.txt", "analog/native/*", "camera/*"),
        "native/bin/analog/analog_live",
    ),
    "replay": Part(replay, "the reader of blackbox logs", ("blackbox",), makes="blackbox-tools/obj/blackbox_decode"),
    "browser": Part(browser, "a browser for the tests that look at pages", makes="browser"),
}
BOARD = Part(
    board,
    "the TX15 screen bridge's own ESP32 firmware between the radio's USB and the goggles' Wi-Fi",
    ("board", "mbedtls"),
    ("parts/board/*", "parts/board/**/*"),
    "board/fw",
    asked=True,
)
OPTIONAL = {
    "dji": Part(
        dji,
        "what goes around DJI's own UI, for the firmware of your goggles (docs/dji.md); fetches Android's compiler, 0.7 GB",
        ("platform", "analog_released", *mods.RELEASED),
        ("dji/build.py", "goggles/build.py", "setup/mods.py", "dji/stage.mts", "dji/*.c", "dji/shim/*", "goggles/ui/*.h"),
        "dji/stage/index",
        ("camera",),
        asked=True,
        needed=system.FOR_DJI,
        optional=("homehud", "txscreen"),
    ),
    "vm": Part(
        vm,
        "what goes around the whole firmware of your goggles in a virtual machine (docs/vm.md); fetches Android's compiler, 0.7 GB",
        (),
        ("sources.toml", "dji/build.py", "dji/shim/*", "dji/wrapper.c", "vm/build.py", "vm/guest/*"),
        "vm/kernel.gz",
        ("camera",),
        asked=True,
        needed=system.FOR_VM,
    ),
    "board": BOARD,
}
ALL = {**PARTS, **OPTIONAL}


def built(name):
    """Is it there, whichever version?"""
    part = ALL[name]
    return (BUILD / part.makes).exists() if part.makes else True


def available(name):
    """Can it be built here: are its sources published, or named in local.toml?"""
    return all(source(one).there for one in ALL[name].sources)


def log_of(name):
    return BUILD / "logs" / f"{name}.log"


def stamp_of(name):
    return BUILD / "stamps" / name


def current(name):
    file = stamp_of(name)
    return built(name) and file.exists() and file.read_text() == ALL[name].stamp()


def make(name):
    """Builds it, unless what is there is up to date. Its stamp is written last, so what broke off is done again."""
    file, stamp = stamp_of(name), ALL[name].stamp()
    file.unlink(missing_ok=True)
    log_of(name).parent.mkdir(parents=True, exist_ok=True)
    log_of(name).unlink(missing_ok=True)
    making.append(name)
    ALL[name].build()
    making.pop()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(stamp)
