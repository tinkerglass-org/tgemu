# SPDX-License-Identifier: AGPL-3.0-or-later
"""The TX15: its screen answers keys and touch, its sticks reach the receiver, and telemetry shows on it."""

import asyncio
import time

from chain import run, trace
from chain.alone import isolate

SYS, EXIT, ENTER = 13, 1, 2  # radio/src/hal/key_driver.h


def screen(folder):
    import numpy as np  # not before isolate(): it starts threads

    data = (folder / "radio/screen").read_bytes()
    return np.frombuffer(data, "<u2", offset=4)


async def main():
    import numpy as np

    from chain import page

    bad = []

    def expect(what, good, detail=""):
        print(f"{'ok  ' if good else 'FAIL'} {what}  {detail}", flush=True)
        if not good:
            bad.append(what)

    async def changes(before, seconds=4):
        """The share of pixels that are others than before."""
        end, share = time.monotonic() + seconds, 0.0
        while time.monotonic() < end and share < 0.05:
            await asyncio.sleep(0.1)
            share = float(np.mean(screen(live.folder) != before))
        return share

    async def press(key):
        for down in (1, 0):
            await live.control({"set": {"radio": ["key", key, down]}})
            await asyncio.sleep(0.15)

    async with run.running("radio", {}, alone=True) as live:
        await asyncio.sleep(12)
        home = screen(live.folder)
        expect("it draws", len(np.unique(home)) > 10, f"{len(np.unique(home))} colours")
        await press(SYS)
        share = await changes(home)
        expect("SYS opens a menu", share >= 0.05, f"{share:.0%} of the screen")
        await press(EXIT)
        await asyncio.sleep(1)
        before = screen(live.folder)
        for down in (1, 0):
            await live.control({"set": {"radio": ["touch", 20, 20, down]}})
            await asyncio.sleep(0.15)
        share = await changes(before)
        expect("a touch on the logo opens a menu", share >= 0.05, f"{share:.0%} of the screen")
        expect("the page gets a PNG of it", (page.radio_png(live.folder, None) or (0, b""))[1][:4] == b"\x89PNG")
        folder = live.folder
    log = list(trace.read(folder / "log.jsonl"))
    sticks = [e["n"] for e in log if e.get("type") == "sticks" and e.get("hop") == "uart"]
    expect("sticks reach the drone", sum(sticks) > 1000, f"{sum(sticks)} frames")
    settings = {e["name"]: e["value"] for e in log if e.get("ev") == "setting"}
    expect("the transmitter took its settings", settings.get("Telem Ratio") == "1:8", str(settings))
    said = (folder / "radio.txt").read_text(errors="replace")
    expect("EdgeTX understood every frame", "CRC error" not in said)
    print("all good" if not bad else "FAILED", folder)
    return bool(bad)


if __name__ == "__main__":
    isolate()
    raise SystemExit(asyncio.run(main()))
