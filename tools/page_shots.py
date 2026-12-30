# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pictures of a running page at both sizes, into runs/shots/: uv run python -m tools.page_shots PORT NAME [seconds to wait]

Also prints what does not fit the width and the page's errors. NAME can be followed by the address after the port with NAME@/?run=...
"""

import base64
import json
import sys
import tempfile
import time
from typing import Any

from chain.browser import Browser
from chain.paths import RUNS

SIZES = ((1440, 900), (390, 844))
SHOTS = RUNS / "shots"
WIDE = """JSON.stringify({page: document.documentElement.scrollWidth - innerWidth, height: document.documentElement.scrollHeight,
 cut: [...document.querySelectorAll('h1,h2,b,span,button,output,li')].filter(e => e.scrollWidth > e.clientWidth + 1
 && getComputedStyle(e).display !== 'inline').map(e => e.textContent.trim().slice(0, 30))})"""


def main():
    port, name, wait = sys.argv[1], sys.argv[2], float((sys.argv[3:] or [8])[0])
    name, _, address = name.partition("@")
    SHOTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        browser = Browser(folder)
        for width, height in SIZES:
            browser.size(width, height)
            browser.open(f"http://127.0.0.1:{port}{address or '/'}")
            time.sleep(wait)
            fits = browser.call("Runtime.evaluate", expression=WIDE)["result"]["value"]
            whole: Any = {"captureBeyondViewport": True} if width < 600 else {}
            if whole:
                whole["clip"] = {"x": 0, "y": 0, "width": width, "height": json.loads(fits)["height"], "scale": 1}
            shot = browser.call("Page.captureScreenshot", format="png", **whole)["data"]
            file = SHOTS / f"{name}-{width}.png"
            file.write_bytes(base64.b64decode(shot))
            print(file, fits, browser.errors)
        browser.process.kill()


if __name__ == "__main__":
    main()
