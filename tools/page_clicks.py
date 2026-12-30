# SPDX-License-Identifier: AGPL-3.0-or-later
"""Presses every control of the page in a real browser, with a mouse at 1440 and a finger at 390:
uv run python -m tools.page_clicks [--cover]

Starts a run of its own (scenario flight), then stores it and goes through the stored page and two runs beside each other. A control
that this file does not know fails too. --cover lays an invisible sheet over the page: then everything has to fail.
"""

import json
import pathlib
import subprocess
import sys
import tempfile
import time
from typing import Any

from chain import page
from chain.browser import Browser
from chain.paths import ROOT

SIZES = ((1440, 900), (390, 844))
COVER = "document.body.insertAdjacentHTML('beforeend', '<div style=\"position:fixed;inset:0;z-index:99\"></div>')"
SEEN = (
    "[...document.querySelectorAll('button, input, a, [tabindex]')]"
    ".filter(e => !e.disabled && e.checkVisibility({visibilityProperty: true}))"
)
TIME = "Number(new URLSearchParams(location.search).get('t'))"
failed = []
browser: Any = None
width = 0


def report(what, good):
    print(f"{'ok  ' if good else 'FAIL'} {width:5d}  {what}", flush=True)
    if not good:
        failed.append(what)


def q(selector, n=0):
    return f"document.querySelectorAll({json.dumps(selector)})[{n}]"


def switches(selector, state, on, off, what):
    """Pressed once it goes to `on`, pressed again back to `off`."""
    count = browser.ask(f"document.querySelectorAll({json.dumps(selector)}).length")
    for n in range(count):
        name = browser.ask(f"{q(selector, n)}.getAttribute('aria-label') ?? {q(selector, n)}.closest('label').textContent.trim()")
        read = state % q(selector, n)
        there = browser.click(selector, n) and browser.until(f"{read} === {json.dumps(on)}")
        back = there and browser.click(selector, n) and browser.until(f"{read} === {json.dumps(off)}", 12)
        report(f"{what}: {name}" + ("" if there else ", at once") + ("" if back else f", is {browser.ask(read)}"), back)
    return count


def live():
    known = switches("#links button", "%s.getAttribute('aria-pressed')", "true", "false", "cut and mend")
    known += switches(".parts button", "%s.closest('[data-part]').dataset.state", "off", "on", "power")
    known += switches("#controls input[type=checkbox]", "%s.checked", False, True, "switch")
    choices = browser.ask("document.querySelectorAll('#controls .choice button').length")
    for n in range(choices):
        pressed = f"{q('#controls .choice button', n)}.getAttribute('aria-pressed') === 'true'"
        good = browser.click("#controls .choice button", n) and browser.until(pressed)
        report(f"choice: {browser.ask(q('#controls .choice button', n) + '.textContent')}", good)
    sliders = browser.ask("document.querySelectorAll('#controls input[type=range]').length")
    for n in range(sliders):
        words = f"{q('#controls input[type=range]', n)}.closest('label').querySelector('output').textContent"
        before = browser.ask(words)
        good = browser.click("#controls input[type=range]", n, 0.3, 0.7) and browser.until(f"{words} !== {json.dumps(before)}")
        time.sleep(1.5)  # the program's answer moves the slider after a second: it has to be the same
        report(
            f"slider: {browser.ask(q('#controls input[type=range]', n) + '.closest("label").textContent')}",
            good and browser.ask(words) != before,
        )
        browser.click("#controls input[type=range]", n, 0.02)
    report("runs open", browser.click("#open") and browser.until("document.querySelectorAll('#runs a').length > 0", 20))
    browser.key("Escape")
    report("runs closed with Escape", browser.until("!document.querySelector('#runs:popover-open')"))
    time.sleep(6)  # EdgeTX was started again
    keys = browser.ask("document.querySelectorAll('.keys button').length")
    look = """(() => { const c = new OffscreenCanvas(48, 32), g = c.getContext('2d');
 g.drawImage(document.querySelector('.lcd img'), 0, 0, 48, 32);
 return [...g.getImageData(0, 0, 48, 32).data].reduce((a, v) => (a * 31 + v) | 0, 7) })()"""
    for key in ("[data-radio='13']", "[data-radio='1']"):
        before = browser.ask(look)
        report(f"key of the radio {key}", browser.click(key) and browser.until(f"{look} !== {before}", 5))
        time.sleep(1)
    every = browser.ask(SEEN + ".length")
    report(f"every control is known: {every}", every == known + choices + sliders + keys + 1)


def near(t, off=0.3):
    good = browser.until(f"Math.abs({TIME} - {t}) < {off}", 3)
    if not good:
        print(f"      wanted {t}, is {browser.ask(TIME)}")
    return good


def stored(seconds):
    known = 0
    report("picture drawn", browser.until("document.querySelector('.camera p').hidden", 10))
    report("press in the timeline", browser.click("#strip", across=0.5) and near(seconds / 2))
    report("drag in the timeline", browser.click("#strip", across=0.3, to=0.6) and near(seconds * 0.6))
    for key, shift, t in (("ArrowRight", False, 1), ("ArrowRight", True, 1.04), ("ArrowLeft", True, 1), ("ArrowLeft", False, 0)):
        browser.key(key, shift)
        report(f"key {'Shift ' if shift else ''}{key}", near(round(seconds * 0.6 + t, 2), 0.11 if not shift else 0.3))
    browser.key("End")
    report("key End", near(seconds, 0.1))
    browser.key("Home")
    report("key Home", near(0, 0.05))
    browser.key("PageDown")
    report("key Page Down", browser.until(f"{TIME} > 1", 2))
    browser.key("PageUp")
    browser.click("#strip", across=0.25)
    clock = "Number(document.querySelector('#strip').getAttribute('aria-valuenow'))"
    for n, (speed, least, most) in enumerate(((1, 3, 5.5), (0.5, 1, 3.5), (0.2, 0, 2))):
        good = browser.click("#speed button", n)
        browser.until("false", 0.4)
        before = browser.ask(clock)
        good = good and browser.click("#play") and browser.until("document.querySelector('#play').getAttribute('aria-label') === 'Pause'")
        time.sleep(4)
        browser.click("#play")
        went = browser.ask(clock) - before
        report(f"plays at {speed}x: {went} s in 4 s", good and least <= went <= most)
    browser.click("#strip", across=0.4)
    browser.key(" ")
    report("key Space plays", browser.until("document.querySelector('#play').getAttribute('aria-label') === 'Pause'", 2))
    browser.key(" ")
    report("key Space stops", browser.until("document.querySelector('#play').getAttribute('aria-label') === 'Play'", 2))
    moments = browser.ask("document.querySelectorAll('#moments button').length")
    for n in range(moments):
        browser.key("Home")
        browser.until(f"{TIME} === 0", 2)
        words = browser.ask(q("#moments button", n) + ".textContent")
        report(f"moment: {words}", browser.click("#moments button", n) and browser.until(f"{TIME} > 0", 2))
    known += 1 + 1 + 3 + moments + 1
    every = browser.ask(SEEN + ".length")
    report(f"every control is known: {every}", every == known)


def beside():
    time.sleep(0.6)  # a tap this soon after the last one is a double tap
    report("runs open", browser.click("#open") and browser.until("document.querySelectorAll('#runs .beside').length > 0", 20))
    good = browser.click("#runs .beside") and browser.until("document.body.classList.contains('two')", 10)
    report("laid beside the one shown", good and browser.until("document.querySelector('#pair .b')?.textContent.trim().length > 2", 10))
    browser.click("#open")
    browser.until("document.querySelectorAll('#runs li > a:first-child').length > 1", 20)
    report(
        "another run opened",
        browser.click("#runs li:not([aria-current]) > a:first-child")
        and browser.until("!document.body.classList.contains('two') && document.querySelectorAll('#moments button').length > 0", 10),
    )


def pages(address, what):
    global width
    for width, height in SIZES:
        browser.size(width, height)
        browser.open(address)
        browser.until("document.querySelectorAll('[data-state=on]').length > 6", 60)
        if "--cover" in sys.argv:
            browser.ask(COVER)
        report("nothing is wider than the page", browser.ask("document.documentElement.scrollWidth") <= width)
        what()


def main():
    global browser
    port = page.free_port(8290)
    program: Any = subprocess.Popen(
        [sys.executable, ROOT / "tgemu", "run", "flight", "--port", str(port)], stdout=subprocess.PIPE, text=True
    )
    folder = pathlib.Path(program.stdout.readline().split("log in ")[1].split(",")[0]).parent
    pages_only: Any = None
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            browser = Browser(profile)
            time.sleep(25)
            pages(f"http://127.0.0.1:{port}/", live)
            program.send_signal(2)
            program.wait(20)
            pages_only = subprocess.Popen(
                [sys.executable, ROOT / "tgemu", "page", folder.name, "--port", str(port)], stdout=subprocess.PIPE, text=True
            )
            assert pages_only.stdout
            address = pages_only.stdout.readline().strip()
            seconds = json.loads((folder / "log.jsonl").read_text().splitlines()[-1])["t"]
            pages(address, lambda: (stored(seconds), beside()))
            for error in browser.errors:
                report(f"error in the page: {error}", False)
            browser.process.kill()
    finally:
        for process in (program, pages_only):
            if process and process.poll() is None:
                process.terminate()
    print(f"{len(failed)} failed" if failed else "every control works", folder)
    return bool(failed)


sys.exit(main())
