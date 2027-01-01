# SPDX-License-Identifier: AGPL-3.0-or-later
"""What can go wrong on the goggles other than the power (cuts.py). Each case gets goggles with version "one" on them, or empty ones, and
says what has to hold. `HOW` has what a case needs of its goggles; KNOWN what we know the platform to do otherwise.
"""

import contextlib
import json
import os
import re
import threading
import time

from goggles import tg
from goggles.build import PLATFORM
from goggles.cuts import end
from goggles.seen import DATA, VENDOR
from setup.mods import network_in_core

DAY = 86400
# What a tap in the menu starts: its folder in run/
APPS = {
    "core.network" if network_in_core(PLATFORM) else "network": "network",
    "screencast": "screencast",
}
KNOWN = {  # what a fault says that the platform is known to have
    "crash_fail": "crashtest is not named",
    "hang_later": "after the UI's thread stopped",
    "crash_later": "crashes nothing",
    "crash_each": "no end after",
    "start_stop": "still running after stop",
    "updates": "versions on /vendor at once",
    "over_usb": "several ADB devices",  # before tinkerglass#405
}
HOW = {
    "fx_push": {"image": None},
    "memory": {"memory_mb": 700},
    "week": {"uptime": 7 * DAY},
    "days_24": {"uptime": 2**31 / 1000 - 40},
    "days_49": {"uptime": 2**32 / 1000 - 40},
    "clock": {"clock": 1000},
    "vendor_full": {"vendor_mb": 13},
    "data_full": {"data_mb": 40},
}


def running(t):
    t.m.boot()
    return t.expect(t.wait(t.m.running, 45), f"the mods did not start: {t.why()}")


def set_and_start(t, mod, *settings):
    """Written while nothing runs, as a user would before a start."""
    t.m.boot()
    t.tg("boot", "off")
    t.tg("stop")
    folder = t.m.path(f"{DATA}/config")
    t.m.sh(f"printf '%s\\n' {' '.join(settings)} > {DATA}/config/{mod}.conf", check=True)
    assert folder.exists()
    return tg.begin(t.m, "start")


def suspects(t, mod):
    crash = t.m.read(f"{DATA}/state/last_crash")
    t.expect(f"suspect={mod}" in crash, f"{mod} is not named: {crash.strip()[:200]!r}")


# ---- mods that misbehave ----


def crash_init(t):
    """A crash in a mod's start: three of them, then the stock UI, and the mod is named."""
    set_and_start(t, "crashtest", "mode=init")
    t.wait(t.m.session, 30)
    t.stock(60, "after a crash loop")
    suspects(t, "crashtest")
    t.tg("config", "crashtest", "mode=none")
    t.tg("start")
    t.becomes_healthy(when="once the mod is good again")


def crash_fail(t):
    set_and_start(t, "crashtest", "mode=fail")
    t.wait(t.m.session, 30)
    t.stock(75, "after a mod that said no")
    suspects(t, "crashtest")


def crash_later(t):
    """crashtest's own crash, 60 s after the start."""
    set_and_start(t, "crashtest", "mode=later")
    t.becomes_healthy()
    t.expect(t.wait(lambda: "killed by signal" in t.m.log(), 40), "crashtest's mode later crashes nothing")


def crash_each(t):
    """A mod that crashes a while after each start. Three within 120 s have to end in the stock UI; slower ones are noted."""
    seconds = t.dice.choice((20, 35, 45, 60))
    set_and_start(t, "rigtest", f"crash_s={seconds}")
    t.wait(t.m.session, 30)
    back = t.wait(lambda: not t.m.session(), 8 * (seconds + 3))
    crashes = t.m.log().count("killed by signal 11")
    t.note(f"EACH {seconds} s: {crashes} crashes, {'then the stock UI' if back else 'and no end'}")
    t.expect(crashes >= 3, f"the UI did not crash as it should have: {crashes}")
    if t.expect(back, f"no end after {crashes} crashes, one each {seconds} s"):
        t.stock(20, "after the crash loop")
        suspects(t, "rigtest")


def crash_boots(t):
    """Two starts in a row at power-on that fail: the third is the stock UI alone."""
    running(t)
    t.becomes_healthy()
    t.m.sh(f"echo mode=init > {DATA}/config/crashtest.conf", check=True)
    t.m.ask(prop=["sys.powerctl", "off"])
    t.m.goes_down()
    for n in (1, 2):
        t.m.boot()
        t.expect(t.wait(lambda: "crash loop" in t.m.log().rsplit("boot: started", 1)[-1], 75), f"start {n} did not end in a crash loop")
        t.stock(20, f"after bad start {n}")
        t.m.cut()
    t.m.boot()
    time.sleep(25)
    t.expect(not t.m.session(), "a third start was tried")
    t.ui_comes(when="with boot start paused")
    t.expect("paused" in t.m.read(f"{DATA}/state/last_boot"), "last_boot does not say paused")


def hang_init(t):
    set_and_start(t, "crashtest", "mode=hang")
    t.wait(t.m.session, 30)
    t.stock(75, "after a mod that hangs in its start")
    suspects(t, "crashtest")


def hang_later(t):
    """The UI's main thread stops when all was healthy: nobody can see or press anything."""
    set_and_start(t, "rigtest", "freeze_s=45")
    t.becomes_healthy()
    time.sleep(12)
    t.expect(not t.answers(), "the UI answers although its thread stands")
    t.wait(lambda: not t.m.session() or t.answers(), 90)
    t.ui_comes(when="90 s after the UI's thread stopped")


def slow(t):
    """A mod whose start takes 12 to 38 s: notes whether it is accepted. The health check ends after 35 s. Here the UI takes 6 s to
    its first picture once the mods have started, so 29 s are left for them. That the two add up on the goggles too is not measured."""
    seconds = t.dice.choice((12, 22, 28, 30, 34, 38))
    set_and_start(t, "rigtest", f"slow_s={seconds}")
    t.wait(t.m.session, 30)
    t.wait(lambda: t.m.healthy() or "not healthy" in t.m.log(), 75)
    healthy = t.m.healthy()
    t.note(f"SLOW {seconds} s: {'healthy' if healthy else 'refused'}")
    t.expect(healthy == (seconds < 29), f"a start of {seconds} s was {'accepted' if healthy else 'refused: ' + t.why()}")
    if not healthy:
        t.stock(20, "after a start that was too slow")


def stalled(t):
    """The goggles are busy: the whole UI stands still for a while during its start, and then goes on."""
    seconds = t.dice.choice((5, 15, 25))
    running(t)
    ui = t.m.session().get("ui")
    t.m.sh(f"kill -STOP {ui}; sleep {seconds}; kill -CONT {ui}", seconds=60)
    t.becomes_healthy(when=f"after it stood still for {seconds} s")


def memory(t):
    """A mod that takes all memory: the kernel kills the biggest. The platform lives on, and in the end there is a UI."""
    t.m.boot()
    t.tg("config", "rigtest", f"eat_mb_s={t.dice.choice((40, 80, 160))}")
    t.m.ask(prop=["sys.powerctl", "off"])
    t.m.goes_down()
    t.m.boot()  # from power-on: what `tg` starts through the shell is outside of the limit
    t.wait(t.m.session, 30)
    t.wait(lambda: "killed by signal 9" in t.m.log(), 90)
    t.expect("killed by signal 9" in t.m.log(), "tgd did not see that the UI was killed")
    t.expect(t.m.pid and t.m.on(), "the goggles went down")
    t.stock(120, "with a mod that takes all memory")


def tgd_dies(t):
    """The supervisor itself is killed, as the kernel may when memory is short."""
    running(t)
    t.becomes_healthy()
    t.m.sh(f"kill -9 {t.m.session()['tgd']}")
    time.sleep(3)
    t.note(
        f"processes: {sorted(line.split('/')[-1][:30] for line in t.m.processes().values() if 'glasses' in line or 'tinkerglass' in line)}"
    )
    t.ui_comes(when="after tgd was killed")
    t.tg("start")
    t.becomes_healthy(when="after tgd was killed")


# ---- use ----


def start_stop(t):
    """All mods, started and stopped again and again: nothing of theirs stays, and the UI is always there."""
    running(t)
    for n in range(3):
        for app in APPS:
            t.tg("dev", "open", app)
        time.sleep(t.dice.uniform(0, 12))
        t.tg("stop")
        t.stock(20, f"after stop {n + 1}")
        ours = [line for line in t.m.processes().values() if VENDOR in line and "usbd" not in line]
        t.expect(not ours, f"still running after stop {n + 1}: {ours[:4]}")
        t.tg("start")
        t.becomes_healthy(when=f"at start {n + 2}")
        t.ui_comes(when=f"at start {n + 2}")
    warned = [line for line in t.m.log().splitlines() if " E " in line]
    t.expect(not warned, f"errors in the log: {warned[:3]}")


def config_running(t):
    """Settings of all mods change at random while everything runs; any the platform accepts must leave it running."""
    running(t)
    declared = {}
    for file in (tg.PLATFORM / "mods").glob("*/mod.json"), (tg.PLATFORM / "mods-external").glob("*/mod.json"):
        for one in file:
            mod = json.loads(one.read_text())
            declared[mod["id"]] = mod.get("config", {})
    for name in ("crashtest", "rigtest", "network", "analog"):
        declared.pop(name, None)
    options = [
        (mod, key, what) for mod, keys in declared.items() for key, what in keys.items() if mod in t.m.read(f"{VENDOR}/current/index")
    ]
    for _ in range(12):
        mod, key, what = t.dice.choice(options)
        value = any_value(t.dice, what)
        if value is None:
            continue
        code, text = t.tg("config", mod, f"{key}={value}", ok=False)
        t.expect(code == 0, f"{mod} {key}={value} was refused: {text[-160:]}")
        t.expect(t.wait(t.m.running, 60), f"the mods do not run after {mod} {key}={value}: {t.why()}")
    t.settings("after many changes")
    t.becomes_healthy(when="after many changes")
    t.ui_comes(when="after many changes")
    t.expect("killed by signal" not in t.m.log(), "the UI crashed")


def any_value(dice, what):
    kind = what["type"]
    if kind == "enum":
        return dice.choice([o["value"] if isinstance(o, dict) else o for o in what["options"]])
    if kind == "bool":
        return dice.choice(("on", "off"))
    if kind == "int":
        step = what.get("step", 1)
        return what["min"] + step * dice.randint(0, (what["max"] - what["min"]) // step)
    return None


@contextlib.contextmanager
def most_versions(t):
    """The most versions that lie on /vendor at the same moment while something goes on."""
    most, over = [], threading.Event()

    def look():
        while not over.wait(0.02):
            with contextlib.suppress(OSError):
                now = t.versions()
                if len(now) > len(most):
                    most[:] = now

    looking = threading.Thread(target=look)
    looking.start()
    yield most
    over.set()
    looking.join()


def updates(t):
    """Three versions after each other while the old one runs, one of its files held open by a stranger, then a removal."""
    running(t)
    held = t.dice.random() < 0.5
    if held:
        t.m.sh(f"(setsid sleep 500 < {VENDOR}/current/index) >/dev/null 2>&1 &")
    for version in ("b", "c"):
        with most_versions(t) as most:
            t.push(version)
        t.expect(len(most) <= 2, f"{len(most)} versions on /vendor at once: {most}, one held open: {held}")
        t.becomes_healthy(when=f"after the update to {version}")
        t.whole(version, when="after the update")
        t.read_only("after an update")
    t.expect(len(t.versions()) <= 2 and not t.leftovers(), f"left on /vendor: {t.versions()} {t.leftovers()}")
    t.tg("uninstall")
    t.stock(30, "after the removal")
    t.expect(t.current() is None and not t.leftovers(), f"left after the removal: {t.leftovers()}")
    t.note(f"after the removal {t.versions()} stays until a restart, for tg-usbd runs from it")
    trigger = [
        file.name
        for file in t.m.path("/cache/upgrade_test").iterdir()
        if "saved_cmd" in file.name.lower() or "client_saved" in file.read_text()
    ]
    t.expect(not trigger, f"the boot trigger outlived the removal: {trigger}")
    t.m.cut()
    t.m.boot()
    t.ui_comes(when="after the removal and a cut")


def upload_cut(t):
    """The PC goes away in the middle of an upload, several times. The next try has to work, and nothing may pile up."""
    running(t)
    sizes = []
    for _ in range(4):
        pushing = tg.begin(t.m, "dev", "push", f"--bundle={tg.RIG}/bundle-b.zip", "--yes")
        time.sleep(t.dice.uniform(0.8, 7))
        end(pushing)
        sizes.append(int(t.m.sh(f"du -sk {DATA}/tmp").stdout.split()[0]))
        if t.dice.random() < 0.5:
            time.sleep(t.dice.uniform(0, 3))
    t.ui_comes(20, "after the PC went away")
    t.push("b")
    t.becomes_healthy(when="after uploads that broke off")
    t.whole("b", when="after uploads that broke off")
    left = int(t.m.sh(f"du -sk {DATA}/tmp").stdout.split()[0])
    t.note(f"temp folder, KB: {sizes}, at the end {left}")
    t.expect(max(sizes) < 40000 and left < 8000, f"uploads pile up: {sizes}, at the end {left} KB")


# ---- full ----


def vendor_full(t):
    """No room for a second version: the update says so, and the old one goes on."""
    running(t)
    code, text = t.push("b", ok=False)
    t.expect(code != 0 and "space" in text, f"the update did not say that there is no room: {code} {text[-200:]}")
    t.whole("a", when="after an update without room")
    t.becomes_healthy(when="after an update without room")
    t.read_only("after an update without room")
    t.expect(not t.leftovers(), f"left on /vendor: {t.leftovers()}")


def data_full(t):
    """Recordings or logs have filled /data, but for a few KB."""
    running(t)
    left = t.dice.choice((0, 8, 64, 3000))
    disk = os.statvfs(t.m.path("/data"))
    t.m.sh(f"head -c {disk.f_bavail * disk.f_frsize - left * 1024} /dev/zero > /data/fill")
    said = t.m.read(f"{DATA}/config/sounds.conf")
    code, text = t.tg("config", "sounds", "volume=80", ok=False)
    now = t.m.read(f"{DATA}/config/sounds.conf")
    t.expect("volume=80" in now if code == 0 else now == said, f"{left} KB left, settings: said {code}, was {said!r}, is {now!r}")
    code, text = t.push("b", ok=False)
    t.note(f"{left} KB left, update: {code} {text[-120:]}")
    t.whole("a", "b", when="with /data full")
    t.ui_comes(when="with /data full")
    t.m.cut()
    t.m.boot()
    t.ui_comes(when="at power-on with /data full")
    time.sleep(35)
    t.ui_comes(when="35 s after power-on with /data full")
    t.note(f"{left} KB left, boot start {'worked' if t.m.session() else 'did not work'}: {t.why()}")
    t.m.sh("rm -f /data/fill /data/more")
    t.push("b")
    t.becomes_healthy(when="once there is room again")
    t.whole("b", when="once there is room again")
    t.settings("after a full /data")


# ---- time ----


def uptime(t):
    """The counters of milliseconds since power-on pass a limit while everything runs."""
    running(t)
    for app, folder in APPS.items():
        t.tg("dev", "open", app)
        # at once: Screen Cast ends after 30 s without a PC, and `tg start` below starts the UI anew and ends them all
        t.expect(t.wait(lambda folder=folder: t.m.read(f"{DATA}/run/{folder}/status"), 15), f"{app} has no status")
    t.becomes_healthy()
    time.sleep(15)
    t.ui_comes(when="past the limit")
    status = t.m.read(f"{DATA}/run/network/status")  # Screen Cast has ended by now; the file alone outlives its program
    pid = re.search(r"^pid=(\d+)$", status, re.M)
    t.expect(pid and "network" in t.m.processes().get(int(pid[1]), ""), f"network does not run past the limit: {status[:60]!r}")
    t.tg("ui", "state")
    t.tg("config", "sounds", "volume=60")
    t.tg("start")
    t.becomes_healthy(when="at a second start")
    log = [line for line in t.m.log().splitlines() if " E " in line]
    t.expect(not log, f"errors in the log: {log[:3]}")


def clock(t):
    """The goggles start in 1970, and get the time while everything runs: from the drone, the phone or `tg clock`."""
    running(t)
    for app in APPS:
        t.tg("dev", "open", app)
    time.sleep(t.dice.uniform(0, 25))
    before = t.m.session()
    if t.dice.random() < 0.5:
        t.tg("clock", "sync")
    else:
        t.m.set_clock(time.time())
    after_clock(t, before)


def clock_back(t):
    """And back: a wrong time from somewhere, years off."""
    running(t)
    before = t.m.session()
    t.m.set_clock(time.time() + t.dice.choice((-20 * 365 * DAY, -3 * DAY, 400 * DAY)))
    after_clock(t, before)


def after_clock(t, before):
    t.becomes_healthy(when="after the clock jumped")
    now = t.m.session()
    t.expect(now.get("ui") == before.get("ui"), f"the UI was started anew: {before} {now}")
    lines = len(t.m.log().splitlines())
    t.tg("config", "sounds", "volume=70")
    t.expect(len(t.m.log().splitlines()) > lines, "the log stands still after the clock jumped")
    t.ui_comes(when="after the clock jumped")
    t.tg("ui", "state")
    t.push("b")
    t.becomes_healthy(when="after an update with another clock")


ALL = {
    case.__name__: case
    for case in (
        crash_init,
        crash_fail,
        crash_later,
        crash_each,
        crash_boots,
        hang_init,
        hang_later,
        slow,
        stalled,
        memory,
        tgd_dies,
        start_stop,
        config_running,
        updates,
        upload_cut,
        vendor_full,
        data_full,
        clock,
        clock_back,
    )
} | dict.fromkeys(("week", "days_24", "days_49"), uptime)
