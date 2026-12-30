# SPDX-License-Identifier: AGPL-3.0-or-later
"""The power goes in the middle of an install, an update, a rollback, a change of settings, a removal or a start. Do the goggles come up
again, with the old version or the new one, and never without a UI?

A cut hits the Nth change of the flash from the start of the work on (flash.c), so the short steps in which a version is swapped are hit
as often as their share of the changes is, and not of the time.
"""

import contextlib
import os
import signal
import subprocess
import time

from goggles import tg
from goggles.build import CARELESS
from goggles.seen import DATA

# name: (what is on the goggles before, what may be there after a cut, its share of all cuts)
SCENES = {
    "install": (None, (None, "a"), 17),
    "update": ("one", ("a", "b"), 30),
    "rollback": ("two", ("a", "b"), 18),
    "settings": ("one", ("a",), 12),
    "start": ("one", ("a",), 18),
    "remove": ("one", (None, "a"), 5),
    "careless": ("one", ("careless",), 0),  # settings on a platform that never syncs: this one has to fail (tests/goggles_flash.py)
}
SETTINGS = (("network", "channel", range(1, 14)), ("sounds", "volume", range(10, 100, 10)))


def settings(t):
    """One change after the other until the power goes. What `tg` said is saved has to be there afterwards."""
    said = {}
    for n in range(200):
        mod, key, values = SETTINGS[n % 2]
        value = values[t.dice.randrange(len(values))]
        said[mod, "next"] = value
        if tg.run(t.m, "config", mod, f"{key}={value}", seconds=30).returncode:
            break
        said[mod, "saved"] = value
        if not t.m.on():
            break
    return said


def end(process):
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def work(t, scene):
    """Starts it. Gives the `tg` that does it, or None."""
    version = {"install": "a", "update": "b"}.get(scene)
    if version:
        return tg.begin(t.m, "dev", "push", f"--bundle={tg.RIG}/bundle-{version}.zip", "--yes")
    if scene == "rollback":
        return tg.begin(t.m, "rollback")
    if scene == "remove":
        return tg.begin(t.m, "uninstall")
    return None


def before(t, scene):
    """Power on, and wait until the work may begin."""
    if scene == "start":
        return
    t.m.boot()
    if SCENES[scene][0]:
        t.expect(t.wait(t.m.running, 40), f"the mods did not start before the cut: {t.why()}")
        if scene == "careless":
            t.m.platform = CARELESS
            t.push("careless")
        if t.dice.random() < 0.5:
            t.becomes_healthy(when="before the cut")
    else:
        time.sleep(1)


def cut(t, scene, total):
    """One cut, and all that has to be true after it."""
    m, (_, allowed, _) = t.m, SCENES[scene]
    before(t, scene)
    at = t.dice.randint(1, total)
    said, doing = {}, None
    if scene == "start":
        m.boot()
        m.cut_at(at)
    else:
        m.cut_at(at)
        doing = work(t, scene)
        if scene in ("settings", "careless"):
            said = settings(t)
    try:
        m.goes_down(120)
    except Exception as error:  # the work was shorter than the last time
        t.note(f"cut by hand: {error}")
        m.cut()
    t.note(f"{scene}: cut at change {at} of about {total}: {last_change(m)}")
    if doing:
        finished = doing.poll() == 0
        end(doing)
        if finished and scene != "remove":
            allowed = ("a",) if scene in ("install", "rollback") else ("b",)
    again(t, allowed, said)


def last_change(m):
    lines = (m.folder / "holder.txt").read_text(errors="replace").splitlines()
    ends = [n for n, line in enumerate(lines) if line.startswith("flash: cut")]
    return lines[ends[-1] - 1] if ends and ends[-1] else "?"


def again(t, allowed, said):
    m = t.m
    was_armed = m.path(f"{DATA}/state/armed").exists()
    t.whole(*allowed, when="after the cut")
    if t.dice.random() < 0.25:  # and once more, in the middle of coming up
        m.boot()
        m.cut_at(t.dice.randint(1, 150))
        time.sleep(t.dice.uniform(1, 30))
        with contextlib.suppress(Exception):
            m.cut()
        t.note(f"cut again: {last_change(m)}")
        t.whole(*allowed, when="after the second cut")
    planted = "/cache/upgrade_test"
    trigger = "client_saved_cmd" in m.read(f"{planted}/upgrade_info") and m.read(f"{planted}/UP_INFO_BLK_UP_TEST_SAVED_CMD")
    m.boot()
    t.ui_comes(when="after the cut")
    installed = t.current()
    t.settings("after the cut")
    check_said(t, said)
    if installed and was_armed:
        started = t.wait(m.running, 40)
        if not started and "starts without a healthy UI, boot start paused" in m.log():
            t.note("PAUSED: two cuts before the mods were healthy")
        elif not started and trigger:
            t.expect(False, f"boot start is on and its trigger was there, but the mods did not start: {t.why()}")
        elif not started:
            t.note("LOST: boot start is on, but its trigger is gone")
    if installed and not m.session():
        t.tg("start")
    if not installed:
        t.push("a")
    t.becomes_healthy(when="after the cut")
    t.ui_comes(when="with the mods")
    t.read_only("after the cut")
    t.whole("a", *allowed, when="at the end")
    if t.dice.random() < 0.3:
        t.push("c")
        t.whole("c", when="after an update that followed")
        t.expect(len(t.versions()) <= 2 and not t.leftovers(), f"/vendor keeps {t.versions()} {t.leftovers()} after an update")
    t.expect(len(t.versions()) <= 2, f"more than two versions: {t.versions()}")


def check_said(t, said):
    for mod, key, _ in SETTINGS[:2]:
        saved, following = said.get((mod, "saved")), said.get((mod, "next"))
        if saved is None:
            continue
        kept = [line.split("=")[1] for line in t.m.read(f"{DATA}/config/{mod}.conf").splitlines() if line.startswith(f"{key}=")]
        t.expect(kept and kept[0] in (str(saved), str(following)), f"{mod} {key} is {kept}, but {saved} was saved")


def count(t, scene):
    """How many changes the work makes when nothing disturbs it."""
    m = t.m
    if scene == "start":
        m.boot()
        t.becomes_healthy()
        return m.changed()
    before(t, scene)
    began = m.changed()
    if scene == "settings":
        for n in range(8):
            t.tg("config", SETTINGS[n % 2][0], f"{SETTINGS[n % 2][1]}={SETTINGS[n % 2][2][n % 3]}")
    else:
        try:
            work(t, scene).wait(150)
        except subprocess.TimeoutExpired:
            t.expect(False, f"{scene} takes more than 150 s")
    return m.changed() - began


def images(t, folder):
    """What the scenes start with: "one" has version a, boot start on and settings of its own; "two" has b too, not settled yet."""
    m = t.m
    m.boot()
    time.sleep(1)
    t.push("a")
    t.tg("boot", "on")
    t.tg("config", "network", "channel=7")
    t.tg("config", "sounds", "volume=30")
    m.ask(prop=["sys.powerctl", "off"])
    m.goes_down()
    m.save(folder / "one.tar")
    m.boot()
    t.becomes_healthy()
    pushing = tg.begin(m, "dev", "push", f"--bundle={tg.RIG}/bundle-b.zip", "--yes")
    t.expect(t.wait(lambda: "-b-" in (t.current() or "") and m.running(), 60), "b was not installed")
    end(pushing)
    t.expect(len(t.versions()) == 2, f"two versions expected: {t.versions()}")
    m.ask(prop=["sys.powerctl", "off"])
    m.goes_down()
    m.save(folder / "two.tar")
