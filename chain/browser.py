# SPDX-License-Identifier: AGPL-3.0-or-later
"""A headless Chromium over its own debugging pipe: pictures, real clicks, taps and keys, with nothing to install."""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time

KEYS = {
    " ": ("Space", 32),
    "ArrowLeft": ("ArrowLeft", 37),
    "ArrowRight": ("ArrowRight", 39),
    "Home": ("Home", 36),
    "End": ("End", 35),
    "PageUp": ("PageUp", 33),
    "PageDown": ("PageDown", 34),
    "Escape": ("Escape", 27),
}
# Where to press: the middle of what can be seen of it. Null when something else lies on top
WHERE = """(() => { const e = document.querySelectorAll(%s)[%d]; if (!e) return null; e.scrollIntoView({block: 'center'});
 const r = e.getBoundingClientRect(), x = r.left + r.width * %f, y = r.top + r.height / 2, top = document.elementFromPoint(x, y);
 return top && (e === top || e.contains(top) || top.contains(e) && top.tagName === 'LABEL') ? [x, y] : null })()"""


class Browser:
    def __init__(self, folder):
        to_read, self.to = os.pipe()
        self.back, from_write = os.pipe()

        def pipes():  # the browser reads from 3 and writes to 4, and both numbers may be taken already
            high = os.dup(to_read), os.dup(from_write)
            high = [os.dup2(fd, 50 + n) for n, fd in enumerate(high)]
            os.dup2(high[0], 3)
            os.dup2(high[1], 4)

        program = shutil.which("chromium") or shutil.which("google-chrome") or sys.exit("no chromium or google-chrome here")
        self.process = subprocess.Popen(
            [
                program,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--remote-debugging-pipe",
                "--password-store=basic",
                f"--user-data-dir={folder}",
            ],
            preexec_fn=pipes,
            close_fds=False,
            stderr=subprocess.DEVNULL,
        )
        os.close(to_read)
        os.close(from_write)
        self.number, self.rest, self.errors = 0, b"", []
        target = self.call("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self.call("Runtime.enable")

    def call(self, method, **params):
        self.number += 1
        message = {"id": self.number, "method": method, "params": params}
        if hasattr(self, "session"):
            message["sessionId"] = self.session
        os.write(self.to, json.dumps(message).encode() + b"\0")
        while True:
            while b"\0" not in self.rest:
                more = os.read(self.back, 1 << 20)
                if not more:
                    raise SystemExit("the browser ended")
                self.rest += more
            line, self.rest = self.rest.split(b"\0", 1)
            answer = json.loads(line)
            if answer.get("method") == "Runtime.exceptionThrown":
                self.errors.append(answer["params"]["exceptionDetails"]["exception"].get("description"))
            if answer.get("id") == self.number:
                if "error" in answer:
                    raise RuntimeError(f"{method}: {answer['error']}")
                return answer["result"]

    def ask(self, script):
        """The value of an expression in the page."""
        said = self.call("Runtime.evaluate", expression=script, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in said:
            raise RuntimeError(f"{script[:80]}: {said['exceptionDetails']}")
        return said["result"].get("value")

    def size(self, width, height):
        self.touch = width < 600
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=self.touch)
        self.call("Emulation.setTouchEmulationEnabled", enabled=self.touch)

    def open(self, url):
        self.call("Page.navigate", url=url)

    def pointer(self, what, x, y):
        """down, move or up: of a finger on a phone, of a mouse elsewhere."""
        if self.touch:
            kind = {"down": "touchStart", "move": "touchMove", "up": "touchEnd"}[what]
            self.call("Input.dispatchTouchEvent", type=kind, touchPoints=[] if what == "up" else [{"x": x, "y": y}])
            return
        kind = {"down": "mousePressed", "move": "mouseMoved", "up": "mouseReleased"}[what]
        self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", buttons=int(what != "up"), clickCount=1)

    def click(self, selector, n=0, across=0.5, to=None):
        """Presses there as a person does, and drags to another part of it. False when it cannot be reached."""
        at = self.ask(WHERE % (json.dumps(selector), n, across))
        if not at:
            return False
        if self.touch:
            time.sleep(0.4)  # two quick taps are one gesture
        self.pointer("down", *at)
        if to is not None:
            wide = self.ask(f"document.querySelectorAll({json.dumps(selector)})[{n}].getBoundingClientRect().width")
            for part in (0.5, 1):
                self.pointer("move", at[0] + (to - across) * wide * part, at[1])
            at[0] += (to - across) * wide
        self.pointer("up", *at)
        return True

    def key(self, name, shift=False):
        code, number = KEYS[name]
        more = {"text": name} if len(name) == 1 else {}
        for kind in ("keyDown", "keyUp"):
            self.call(
                "Input.dispatchKeyEvent",
                type=kind,
                key=name,
                code=code,
                windowsVirtualKeyCode=number,
                modifiers=8 if shift else 0,
                **(more if kind == "keyDown" else {}),
            )

    def until(self, script, seconds=6.0):
        """Waits for it to become true."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            with contextlib.suppress(RuntimeError):  # between two pages
                if self.ask(script):
                    return True
            time.sleep(0.1)
        return False
