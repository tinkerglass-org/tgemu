# SPDX-License-Identifier: AGPL-3.0-or-later
"""The platform's web app, as it is published, in a headless browser against the rig: python -m tests.goggles_app [FOLDER for pictures]
In a network of its own, so neither the app nor the goggles reach anything outside. Judged by the goggles' files, not by what the app says.
"""

import base64
import json
import pathlib
import subprocess
import sys
import tempfile
import time

from chain import child
from chain.alone import isolate
from chain.browser import Browser
from chain.paths import ROOT
from goggles.build import PLATFORM
from goggles.seen import DATA, VENDOR, last
from setup.mods import network_in_core

SKIPPED = 77  # tests/all.py

BUTTON = """(() => { const e = [...document.querySelectorAll('main button, dialog button')].find((e) => e.offsetParent && !e.disabled &&
 new RegExp(%s, 'i').test((e.getAttribute('aria-label') || '') + '|' + e.textContent.trim())); e?.click(); return !!e })()"""
SET = """(() => { const e = document.querySelector(%s); if (!e) return false; e.value = %s;
 for (const kind of ['input', 'change']) e.dispatchEvent(new Event(kind, { bubbles: true })); return true })()"""


class App:
    def __init__(self, url, pictures):
        self.browser, self.pictures, self.wrong = Browser(tempfile.mkdtemp(prefix="app-")), pictures, []
        self.browser.size(1440, 900)
        self.browser.open(f"{url}app/")

    def expect(self, what, true, seconds=5):
        ends = time.monotonic() + seconds
        while not true() and time.monotonic() < ends:
            time.sleep(0.2)
        good = true()
        print(f"{'ok  ' if good else 'FAIL'} {what}", flush=True)
        if not good:
            self.wrong.append(what)
            print("     ", self.text()[:700])
        self.picture(what)

    def press(self, label, seconds=10):
        ends = time.monotonic() + seconds
        while not self.browser.ask(BUTTON % json.dumps(label)):
            if time.monotonic() > ends:
                self.wrong.append(f"no button {label}")
                print(f"FAIL no button {label}: {self.text()[:900]}")
                return
            time.sleep(0.2)

    def set(self, selector, value):
        if not self.browser.ask(SET % (json.dumps(selector), json.dumps(value))):
            self.wrong.append(f"no {selector}")

    def text(self):
        return " / ".join(self.browser.ask("(document.querySelector('main') || document.body).innerText").split("\n"))

    def says(self, words):
        return lambda: words in self.text()

    def picture(self, name):
        if self.pictures:
            data = self.browser.call("Page.captureScreenshot", format="png")["data"]
            (self.pictures / f"{name.replace(' ', '-').replace(':', '')[:40]}.png").write_bytes(base64.b64decode(data))


def main():
    if network_in_core(PLATFORM):
        print("not for this platform's web app: it has other words and pages than the pinned one's")
        return SKIPPED
    pictures = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else None
    run = child.start([sys.executable, ROOT / "tgemu", "goggles", "8390"], stdout=subprocess.PIPE, text=True)
    url = next(line.strip() for line in run.stdout if line.startswith("http"))
    m = last()
    m.until(m.healthy, 90, "the mods")
    app = App(url, pictures)
    index = f"{VENDOR}/current/index"

    app.press(r"\|Connect$")
    app.expect("connected over the link", app.says("Mods are running"), 15)
    app.expect("it shows the version", app.says(m.read(index).split("version ")[1].split()[0]))
    app.press(r"\|Sounds$")
    app.set("#sounds-volume", "120")
    app.expect("a setting is in the goggles", lambda: "volume=120" in m.read(f"{DATA}/config/sounds.conf"))
    app.browser.ask("document.querySelector('#boot-start').click()")
    app.expect("boot start is on", lambda: m.path(f"{DATA}/state/armed").exists())
    app.press(r"\|Logs$")
    app.expect("the log is there", app.says("sound set:"))

    app.press(r"\|Mods$")
    app.press("Add or remove mods")
    app.press("^Remove Template")
    app.press(r"\|Review$")
    app.press(r"\|Install$", 60)  # it asks its proxy about every mod first, and here nobody answers
    app.expect("an install over the link took a mod off", lambda: m.read(index) and "mod template" not in m.read(index), 40)
    app.expect("the app says that they are healthy", lambda: "Mods are running" in app.text() and "Making sure" not in app.text(), 70)
    app.expect("and they are", m.healthy, 1)
    app.expect("the setting is still there", lambda: "volume=120" in m.read(f"{DATA}/config/sounds.conf"))

    power = (
        "fetch('/do', {method: 'POST', body: JSON.stringify({power: '%s'})}).then((r) => r.status)"  # the rig's own page has the battery
    )
    app.browser.ask(power % "cut")
    app.expect("a pulled battery: the app has lost them", lambda: "Mods are running" not in app.text(), 10)
    app.browser.ask(power % "on")
    app.expect("boot start brings the mods back", m.healthy, 90)
    app.expect("the app has found them again", app.says("Mods are running"), 25)
    app.press(r"\|Stop mods$")
    app.expect("the mods are stopped", lambda: not m.session(), 30)
    app.expect("the app knows", lambda: "Mods are running" not in app.text(), 10)
    if app.browser.errors:
        app.wrong.append(f"errors in the page: {app.browser.errors[:3]}")
    run.terminate()
    run.wait(20)
    for line in app.wrong:
        print("FAIL", line)
    print("the web app and the goggles: ok" if not app.wrong else "FAILED")
    return 1 if app.wrong else 0


if __name__ == "__main__":
    isolate()
    sys.exit(main())
