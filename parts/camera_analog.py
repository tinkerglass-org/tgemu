# SPDX-License-Identifier: AGPL-3.0-or-later
"""The drone's camera twice: into DJI's video link as camera_world.py has it, and as an analog one into a 5.8 GHz video
transmitter, whose signal the Analog mod receives and decodes with its own viewer (analog/native/live.c). The page can show either.

Settings: vtx ("25 mW"), vtx_on, vtx_mhz (the transmitter's channel), channel_mhz (the goggles'), antennas (Best of 4, Two, All four),
weak_recovery, analog (more settings of the mod, "key=value" lines), air (more of the air's, "key=value" lines: analog/native/air.c).
"""

import asyncio
import os
import pathlib
import subprocess
import sys

from chain import child
from chain.paths import BIN
from parts import camera_world as world

part = world.part
folder = pathlib.Path(part.folder)
OF_MOD = ("antennas", "weak_recovery", "analog")
OF_AIR = ("vtx", "vtx_on", "vtx_mhz", "channel_mhz", "capture", "air")


def write(path, lines):
    new = path.with_suffix(".new")
    new.write_text("".join(f"{line}\n" for line in lines if line))
    os.replace(new, path)


def tell():
    s = part.set
    (folder / "analog").mkdir(exist_ok=True)
    write(
        folder / "analog/analog.conf",
        [
            f"antennas={s.get('antennas', 'All four')}",
            f"weak_recovery={int(bool(s.get('weak_recovery')))}",
            *str(s.get("analog", "")).splitlines(),
        ],
    )
    mhz = s.get("vtx_mhz", 5695)
    write(
        folder / "air",
        [
            f"power_mw={str(s.get('vtx', '25 mW')).split()[0]}",
            f"on={int(bool(s.get('vtx_on', True)))}",
            f"tx_mhz={mhz}",
            f"channel={s.get('channel_mhz', mhz)}",
            f"seed={s.get('seed', 1)}",
            f"capture={os.path.abspath(s['capture']) if s.get('capture') else ''}",
            *str(s.get("air", "")).splitlines(),
        ],
    )


async def viewer():
    """As the mod's service: a new start when the viewer ends, which it does itself when the antennas change."""
    running = None

    def changed(new):
        if any(k in new for k in OF_MOD + OF_AIR):
            tell()
        if ("channel_mhz" in new or "capture" in new) and running:
            running.terminate()

    part.changed = changed
    tell()
    while True:
        running = child.start(
            [BIN / "analog/analog_live", part.folder],
            stdin=subprocess.DEVNULL,
            stdout=sys.stderr,
            stderr=sys.stderr,
            env={**os.environ, "OMP_WAIT_POLICY": "passive"},
        )
        while running.poll() is None:
            await asyncio.sleep(0.05)
        part.say(ev="note", text=f"the analog viewer ended: {running.returncode}, starts again")
        await asyncio.sleep(0.3)


async def main():
    os.environ["TGEMU_RAW"] = str(folder / "raw")
    await asyncio.gather(world.main(), viewer())


if __name__ == "__main__":
    part.run(main)
