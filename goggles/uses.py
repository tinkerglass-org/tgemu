# SPDX-License-Identifier: AGPL-3.0-or-later
"""`tg` as a pilot uses it, each answer held against the goggles' own files and screen. Cases for goggles/checks.py."""

import json
import re
import time

from goggles import tg
from goggles.air import Client
from goggles.build import BEFORE, PLATFORM, RIG
from goggles.judge import Dark
from goggles.seen import DATA, VENDOR
from setup.mods import network_in_core

RELEASE = RIG / "release"


def mods(t):
    """{mod: version} of what is on /vendor, without the core."""
    lines = [line.split() for line in t.m.read(f"{VENDOR}/current/index").splitlines() if line.startswith("mod ")]
    return {line[1]: line[2] for line in lines if not line[1].startswith("core.")}


def install(t):
    """A platform without mods and mods as ZIPs: look, install, update, one that crashes, removal."""

    def tg_install(version, *zips, ok=True, more=()):
        files = [str(RELEASE / f"{name}.zip") for name in zips]
        return t.tg("install", f"--bundle={RELEASE}/platform-{version}.zip", *files, *(more or ("--yes",)), ok=ok)

    t.m.boot()
    time.sleep(1)
    tg_install("a", "sounds-old", more=("--dry-run",))
    t.expect(t.current() is None and not t.m.path(VENDOR).exists(), "a dry run has installed something")
    tg_install("a", "sounds-old", "rigtest")
    t.expect(mods(t).keys() == {"sounds", "rigtest"}, f"installed: {mods(t)}")
    t.becomes_healthy()
    t.tg("boot", "on")
    t.tg("config", "sounds", "volume=70")
    old = mods(t)["sounds"]
    tg_install("b", "sounds-new", "qol")
    t.expect(mods(t) == {"sounds": "9.0.0", "rigtest": "1.0.0", "qol": mods(t).get("qol")}, f"after the update from {old}: {mods(t)}")
    t.expect("volume=70" in t.m.read(f"{DATA}/config/sounds.conf"), "the update lost a setting")
    good = t.current()
    code, text = tg_install("b", "rigtest-bad", ok=False)
    t.expect(code != 0 and "rolled back" in text and "rigtest" in text, f"a mod that crashes: {code} {text[-200:]}")
    t.expect(t.current() == good and mods(t)["rigtest"] == "1.0.0", f"not back at the good one: {t.current()} {mods(t)}")
    t.becomes_healthy(when="after the way back")
    t.expect(t.m.path(f"{DATA}/state/armed").exists(), "boot start is off after the way back")
    t.ui_comes(when="after the way back")
    tg_install("b", more=("--remove", "rigtest", "--yes"))
    t.expect("rigtest" not in mods(t) and "sounds" in mods(t), f"after the removal of one mod: {mods(t)}")
    t.whole("b", when="at the end")
    t.read_only("at the end")
    t.m.cut()
    t.m.boot()
    t.becomes_healthy(when="after a power cut, by boot start")


def tg_use(t):
    """Status, settings, console, log, boot start and a rollback without a version to go back to."""
    t.m.boot()
    t.becomes_healthy()
    status = tg.ask(t.m, "status")["status"]
    t.expect(status["dir"] == t.current(), f"status names {status['dir']}, current is {t.current()}")
    t.expect(status["session"]["info"]["uiPid"] == int(t.m.session()["ui"]), f"status: another UI than {t.m.session()}")
    conf = f"{DATA}/config/sounds.conf"
    was = t.m.read(conf)
    for wrong in ("nokey=1", "volume=999", "volume=loud"):
        code, _ = t.tg("config", "sounds", wrong, ok=False)
        t.expect(code != 0 and t.m.read(conf) == was, f"a wrong setting was taken: {wrong}: {t.m.read(conf)!r}")
    t.tg("config", "sounds", "volume=50")
    t.expect("volume=50" in t.m.read(conf), "a setting is not in its file")
    pictures = t.pictures()
    t.tg("ui", "go", "Mods/Sounds")
    t.expect(t.pictures() > pictures, "the console opened and the screen did not change")
    t.tg("ui", "set", "Volume", "80")
    t.tg("ui", "expect", "row:Volume=80")
    code, _ = t.tg("ui", "expect", "row:Volume=81", ok=False)
    t.expect(code != 0, "tg ui expects anything")
    t.expect("volume=80" in t.m.read(conf), "the console's setting is not in its file")
    t.tg("ui", "close")
    _, log = t.tg("logs", "--mod=sounds")
    t.expect("sounds[" in log and "background[" not in log, f"the log of one mod: {log[:200]}")
    code, text = t.tg("rollback", ok=False)
    t.expect(code != 0 and "no previous" in text and t.m.session(), f"a rollback to nothing: {code} {text[-100:]}")
    planted = t.m.path("/cache/upgrade_test/UP_INFO_BLK_UP_TEST_SAVED_CMD")
    t.tg("boot", "off")
    t.expect(not planted.exists() and not t.m.path(f"{DATA}/state/armed").exists(), "boot start is on after off")
    t.m.ask(prop=["sys.powerctl", "off"])
    t.m.goes_down()
    t.m.boot()
    time.sleep(15)
    t.expect(not t.m.session(), "the mods started with boot start off")
    t.tg("start")
    t.tg("boot", "on")
    t.expect(planted.exists(), "boot start is off after on")
    t.tg("stop")
    t.stock(20, "after tg stop")


def go_back(t):
    """An update that nobody has settled yet, and `tg rollback`: the old version comes back whole, with its settings."""
    t.m.boot()
    t.wait(t.m.running, 45)
    t.whole("b", when="before")
    t.tg("rollback")
    t.whole("a", when="after the rollback")
    t.tg("start", "--full")
    t.becomes_healthy(when="after the rollback")
    t.whole("a", when="after the start")
    t.settings("after the rollback")
    t.expect("channel=7" in t.m.read(f"{DATA}/config/network.conf"), "the rollback lost a setting")
    version = re.search(r"version=(\S+)", t.m.read(f"{DATA}/run/session") or "")
    t.expect(version and version[1].endswith("-a"), f"another tgd runs: {json.dumps(t.m.session())}")


def network_moves(t):
    """An update from a TinkerGlass with Network as a mod to one with it in the core, by the new `tg`, and back. The hotspot's name and
    password stay, a phone gets on it each time, and Screen Cast 0.8.0, from before the move, finds the link."""
    conf, password = f"{DATA}/config/network.conf", "a-long-pass-phrase"
    t.m.platform = str(BEFORE)
    t.m.boot()
    time.sleep(1)
    t.push("before")
    t.becomes_healthy()
    for setting in ("mode=hotspot", "ap_ssid=mine", f"ap_psk={password}", "channel=11"):
        t.tg("config", "network", setting)
    had = t.m.read(conf)
    t.expect(password in had, f"the password is not in {conf}")
    hotspot(t, "with Network as a mod")

    t.m.platform = str(PLATFORM)
    t.tg("install", f"--bundle={RELEASE}/platform-b.zip", str(RELEASE / "screencast.zip"), "--yes")
    t.whole("b", when="after the update")
    t.becomes_healthy(when="after the update")
    now = re.findall("^mod (.*network) ", t.m.read(f"{VENDOR}/current/index"), re.M)
    t.expect(now == ["core.network"], f"Network after the update: {now}")
    t.expect(t.m.read(conf) == had, "the update changed Network's settings")
    for name in ("network", "core.network"):
        _, said = t.tg("config", name, "--show-secrets")
        t.expect(password in said, f"tg config {name} does not know the password: {said[-200:]}")
    hotspot(t, "with Network in the core")
    said = t.m.sh(f"TG_RUN_DIR={DATA}/run/network TG_CONFIG_FILE={conf} {VENDOR}/current/mods/network/bin/network status").stdout
    t.expect("state=up" in said, f"the program where older mods start it: {said[-200:]}")
    program = t.m.path(f"{VENDOR}/current/mods/screencast/bin/screencast_bridge").read_bytes()
    t.expect(b"mods/network/bin/network" in program, "this Screen Cast is not from before the move")
    t.tg("dev", "open", "screencast", "--args=--network")  # without it a request means USB, only a tap looks for the network
    there = t.wait(lambda: "192.168.4.1" in t.m.read(f"{DATA}/run/screencast/status"), 15)
    t.expect(there, f"Screen Cast does not find the link: {t.m.read(f'{DATA}/run/screencast/status')!r}")

    t.tg("rollback")
    t.whole("before", when="after the rollback")
    t.m.platform = str(BEFORE)
    t.tg("start", "--full")
    t.becomes_healthy(when="after the rollback")
    t.expect(t.m.read(conf) == had, "the rollback changed Network's settings")
    hotspot(t, "after the rollback")


def hotspot(t, when):
    """Switched on, and a phone gets an address on it."""
    core = "mod core.network " in t.m.read(f"{VENDOR}/current/index")
    t.tg("dev", "open", "core.network" if core else "network")
    state = f"{DATA}/run/network/network.state"
    t.expect(t.wait(lambda: "state=up" in t.m.read(state), 30), f"no hotspot {when}: {t.m.read(state)!r}")
    t.expect("ssid=mine" in t.m.read(state), f"another hotspot {when}: {t.m.read(state)!r}")
    phone = Client(t.m)
    try:
        got = phone.join()
        t.expect((got or "").startswith("192.168.4."), f"no address on the hotspot {when}: {got}")
    finally:
        phone.leave()


def over_usb(t):
    """`tg` on the goggles' USB link while adb lists another device too. What it does ends the mods, and the link with them: it has to come
    back to the same goggles, and the mods have to run."""
    moves = network_in_core(PLATFORM)  # then there is an older TinkerGlass to update from, whose tgd refuses the switch and is restarted
    t.m.platform = str(BEFORE if moves else PLATFORM)
    t.m.boot()
    time.sleep(1)
    t.push("before" if moves else "a")
    t.becomes_healthy()
    t.m.platform = str(PLATFORM)
    tg.by_usb(t.m, others=1)
    t.tg("status")
    t.expect(re.search(r'link 0: hello from "tg ', t.m.log()), "tg did not take the USB link")
    if moves:
        code, _ = t.tg("install", f"--bundle={RELEASE}/platform-b.zip", "--yes")
        t.whole("b", when="after an update over USB")
    else:
        code, _ = t.tg("start", "--full")
    if code == 0:  # else that is the fault, and the mods do not run because of it
        t.becomes_healthy(40, "after tg ended them")


def dark(t):
    """How long the screen has no UI while TinkerGlass takes it over, hands it back or changes it. DJI's start-up is the stand-in's, as
    measured; that nothing comes between two versions, and that nothing is added, is TinkerGlass's."""
    look = Dark(t.m)
    t.m.boot()
    look.ends()  # DJI's own start-up
    t.push("a")
    t.becomes_healthy()
    for what, do, usual in (
        ("a change to another version", lambda: t.push("b"), [6.1]),
        ("tg stop", lambda: t.tg("stop"), [2.4, 2.4]),
        ("tg start", lambda: t.tg("start", "--full"), [6.8]),
    ):
        look = Dark(t.m)
        do()
        gaps = look.ends()
        t.note(f"{what}: dark for {gaps} s, on the goggles {usual}")
        t.expect(len(gaps) == len(usual) and all(abs(a - b) < 1.5 for a, b in zip(gaps, usual, strict=True)), t.notes[-1])


HOW = {
    "install": {"image": None},
    "go_back": {"image": "two"},
    "network_moves": {"image": None},
    "over_usb": {"image": None},
    "dark": {"image": None},
}
ALL = {case.__name__: case for case in (install, tg_use, go_back, over_usb, dark)}
if network_in_core(PLATFORM):
    ALL["network_moves"] = network_moves
