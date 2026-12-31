# SPDX-License-Identifier: AGPL-3.0-or-later
"""Does each mod do on the goggles what it is for? Seen on the screen's pixels, in the notes of the buzzer or in the log. For checks.py.

A setting has to change what is seen, and its old value has to bring the old picture back, pixel for pixel.
"""

import itertools
import math
import struct
import subprocess
import time
from typing import Any

from goggles import head
from goggles.seen import DATA


def screen(t):
    """The picture as it is, once it has stopped changing."""
    had = None
    for _ in range(40):
        data = (t.m.dev / "frame").read_bytes()
        if had and data[64:] == had[64:] and struct.unpack_from("<I", data, 4)[0] % 2 == 0:
            return data[64:]
        had = data
        time.sleep(0.12)
    return had[64:]


def ready(t, flight="10"):
    t.m.boot()
    t.becomes_healthy()
    t.m.ask(flight=flight)
    time.sleep(0.5)


def shows(t, mod, setting, other, was, look=screen):
    """The setting changes the picture, and its old value brings it back."""
    before = look(t)
    t.tg("config", mod, f"{setting}={other}")
    t.wait(t.m.running, 60)
    t.expect(t.wait(lambda: look(t) != before, 4), f"{mod} {setting}={other} changes nothing on the screen")
    t.tg("config", mod, f"{setting}={was}")
    t.wait(t.m.running, 60)
    t.expect(t.wait(lambda: look(t) == before, 6), f"{mod} {setting}={was} does not bring the old picture back")


def in_menu(*keys):
    """The picture behind these keys; the way back is left as it was."""

    def look(t):
        t.m.press(*keys)
        seen = screen(t)
        t.m.press(*["BACK"] * len(keys))
        return seen

    return look


def fx_background(t):
    ready(t, "00")
    for picture in ("Aurora", "Stars", "Contours"):
        shows(t, "background", "picture", picture, "tinkerglass")


def fx_themes(t):
    ready(t)
    for palette in ("Neon", "Original", "XP"):
        shows(t, "themes", "palette", {"XP": "Windows 98"}.get(palette, palette), "Tinkerglass", in_menu("OK"))


def fx_osd_fonts(t):
    ready(t)
    shows(t, "osd_fonts", "goggles_font", "atkinson", "dji")

    def canvas(t):
        """The first sheet of the flight controller's overlay, which one line of the menu switches on, further and off."""
        t.m.press("OK", "DOWN", "OK", "BACK")
        seen = screen(t)
        t.m.press("OK", "DOWN", *["OK"] * 4, "BACK")
        return seen

    shows(t, "osd_fonts", "font", "clarity", "auto", canvas)


def fx_qol(t):
    ready(t)
    for part in ("rec", "sd", "goggles_bat", "guides"):
        shows(t, "qol", f"hide_osd_{part}", "on", "off")
    shows(t, "qol", "reverse_up_down", "on", "off", in_menu("OK", "DOWN"))
    before = screen(t)
    t.m.ask(flight="11")
    t.wait(lambda: screen(t) != before, 3)
    armed = screen(t)
    t.m.key("TAP")
    time.sleep(0.6)
    t.expect(screen(t) == armed, "a double tap opened Real View while armed")
    t.tg("config", "qol", "block_tap_armed=off")
    t.wait(t.m.running, 60)
    time.sleep(1.5)
    t.m.key("TAP")
    t.expect(t.wait(lambda: screen(t) != armed, 3), "a double tap does nothing with the block off")


def fx_aircraft_list(t):
    ready(t)
    shows(t, "aircraft_list", "show_159", "off", "on", in_menu("OK", "OK"))  # not 152: the one in use stays in the list


def fx_sounds(t):
    ready(t)
    notes = t.m.dev / "buzzer"

    def pressed():
        had = notes.stat().st_size if notes.exists() else 0
        t.m.press("OK")
        time.sleep(0.8)
        t.m.press("BACK")
        time.sleep(0.8)
        with open(notes) as f:
            f.seek(had)
            return [line.split()[-3:] for line in f]

    heard = {}
    for sound in ("Wood", "Chime", "Tick", "Original", "Off"):
        t.tg("config", "sounds", f"sound={sound}")
        time.sleep(0.7)
        heard[sound] = pressed()
    t.expect(not heard.pop("Off"), "Off still sounds")
    t.expect(all(heard.values()) and len({str(n) for n in heard.values()}) == len(heard), f"sounds alike or silent: {heard}")


def fx_template(t):
    """Its setting reaches it, and its row on Home says so. Its hook of open() has nothing to catch here: our UI uses openat()."""
    ready(t)
    row = t.m.read(f"{DATA}/run/template/status")
    t.tg("config", "template", "watch_opens=on")
    t.wait(t.m.running, 60)
    t.expect(t.wait(lambda: t.m.read(f"{DATA}/run/template/status") not in ("", row), 5), f"its row stays {row!r}")
    t.expect("ready (watch_opens=1)" in t.m.log(), "its setting does not reach it")


def fx_pcdisplay(t):
    """It takes the screen for a picture that it decodes, and the buttons, and BACK gives both back."""
    ready(t)
    before = screen(t)
    t.tg("dev", "open", "pcdisplay")
    t.expect(t.wait(lambda: screen(t) != before, 5), "PC Display does not take the screen")
    video = (t.m.dev / "display/plane").read_text().split("plane 5")[0]
    t.expect(
        "fmt: yuv420sp-8" in video, f"its waiting screen is not decoded: {video} {t.m.read(f'{DATA}/run/pcdisplay/bridge.log')[-600:]}"
    )
    time.sleep(2.5)  # it takes no BACK in its first 2 s
    t.m.press("BACK")
    t.expect(t.wait(lambda: screen(t) == before, 8), f"BACK does not end PC Display: {t.m.read(f'{DATA}/run/pcdisplay/status')}")
    t.ui_comes(when="after PC Display")


TAKE = """
import fcntl, os, struct, sys, time
event = struct.Struct("<qqHHi")
ok = os.open("/dev/input/event0", os.O_RDWR)
print("ready", flush=True)
while event.unpack(os.read(ok, event.size))[2:] != (1, 28, 1):
    pass
if "let-go" in sys.argv:
    os.write(ok, event.pack(0, 0, 1, 28, 0))
fcntl.ioctl(ok, 0x40044590, 1)  # EVIOCGRAB
time.sleep(0.8)
"""


def fx_push(t):
    """A program that takes the buttons between a press and its release leaves the key down for the UI, which then loses the next
    press; one that writes the release first does not (seen on the goggles: a mod's panel)."""
    t.m.boot()
    t.ui_comes(when="at power-on")

    def opens():
        had = t.pictures()
        t.m.press("OK")
        return t.wait(lambda: t.pictures() != had, 1)

    for how, next_push in (("", False), ("let-go", True)):
        taking: Any = subprocess.Popen(t.m.enter("/usr/bin/python3", "-c", TAKE, how), stdout=subprocess.PIPE, text=True)
        taking.stdout.readline()
        t.expect(opens(), "OK opens no menu")
        taking.wait(10)
        t.m.press("BACK")
        time.sleep(0.3)
        t.expect(opens() == next_push, f"the push after a taken one {'is lost' if next_push else 'is not lost'} {how}")
        t.m.press("BACK")
        t.expect(opens(), f"the second push after a taken one is lost {how}")
        t.m.press("BACK")


def fx_head(t):
    """The hub passes on 100 attitudes a second, each stamped with its moment, and the head follows its track."""
    t.m.boot()
    t.becomes_healthy()
    t.m.ask(head=[30, 0, 0])
    got = t.m.poses(10)
    stamps = [stamp for _, stamp in got]
    # the last one of the 10 s can be late
    t.expect(abs(len(got) - 1000) <= 3, f"{len(got)} attitudes in 10 s")
    t.expect({b - a for a, b in itertools.pairwise(stamps)} == {10000}, "an attitude was lost, or its stamp is not its moment")
    yaw = {round(math.degrees(2 * math.atan2(z, w)), 2) for (w, _, _, z), _ in got[50:]}
    t.expect(yaw == {30.0}, f"a still head at 30 degrees is at {yaw}")
    t.m.ask(head={"track": head.swing(15, 2), "repeats": True})
    yaw = [math.degrees(2 * math.atan2(z, w)) for (w, _, _, z), _ in t.m.poses(4)[50:]]
    fastest = max(abs(b - a) * 100 for a, b in itertools.pairwise(yaw))
    t.expect(abs(max(yaw) - 15) < 0.05 and abs(min(yaw) + 15) < 0.05, f"a swing of 15 degrees goes from {min(yaw)} to {max(yaw)}")
    t.expect(abs(fastest - 15 * math.pi) < 0.5, f"its fastest is {fastest} degrees a second")


ALL = {name: case for name, case in list(globals().items()) if name.startswith("fx_")}
