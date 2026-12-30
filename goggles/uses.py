# SPDX-License-Identifier: AGPL-3.0-or-later
"""`tg` as a pilot uses it, each answer held against the goggles' own files and screen. Cases for goggles/checks.py."""

import json
import re
import time

from goggles import tg
from goggles.build import RIG
from goggles.seen import DATA, VENDOR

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


HOW = {"install": {"image": None}, "go_back": {"image": "two"}}
ALL = {case.__name__: case for case in (install, tg_use, go_back)}
