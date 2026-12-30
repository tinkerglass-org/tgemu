# SPDX-License-Identifier: AGPL-3.0-or-later
"""Does the page know nothing of our stand-in UI? Runs it with another one (pattern.py): python -m tests.goggles_seam"""

import json
import subprocess
import sys
import time
import urllib.request
from typing import Any

from chain.paths import BUILD, ROOT
from goggles.seen import Failed, last


def main():
    run: Any = subprocess.Popen([ROOT / "tgemu", "goggles", "8377", "--ui", "pattern"], stdout=subprocess.PIPE, text=True)
    try:
        url = next(line.strip() for line in run.stdout if line.startswith("http"))

        def do(**ask):
            asked = urllib.request.Request(f"{url}do", json.dumps(ask).encode(), {"Origin": url.rstrip("/")})
            return urllib.request.urlopen(asked).read()

        goggles = last()
        assert goggles.ui == "pattern", goggles.ui
        sizes = []
        for down in (False, True):  # six blocks are for keys; a white one compresses to another size than none
            do(key="OK", down=down)
            time.sleep(0.2)
            sizes.append(len(goggles.picture()))
        assert abs(sizes[1] - sizes[0]) > 500, f"the key does not show: {sizes}"
        state = json.loads(urllib.request.urlopen(f"{url}state").readline().removeprefix(b"data: "))
        assert state["mood"] == "stock" and not state["can"], state
        goggles.config["private"] = True
        try:
            goggles.snap(BUILD / "no.jpg")
            raise AssertionError("a picture of a private UI went into the repository")
        except Failed:
            goggles.blink()
    finally:
        run.terminate()
        run.wait(15)
    print("another UI behind the page: ok")


sys.exit(main())
