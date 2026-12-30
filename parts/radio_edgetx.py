# SPDX-License-Identifier: AGPL-3.0-or-later
"""The RadioMaster TX15: EdgeTX's simulator build (parts/edgetx/tgemu_radio.cpp), its internal module port joined to the ELRS transmitter.

Frames pass both ways unchanged. chain.settings writes the ELRS settings of the scenario into the same port, as the ELRS script does.
The pilot (chain.pilot) moves the sticks, switch SE (channel 5, arm) and switch SB (channel 7, flight mode); the model in
parts/edgetx/settings/ maps them. Without a pilot: throttle low, SE follows `armed`.

Changed settings that the page sends: radio = ["key", N, 0|1], ["turn", STEPS] or ["touch", X, Y, 0|1].
"""

import asyncio
import math
import os
import pathlib
import shutil
import sys
import time
from typing import Any

from chain import child, crsf
from chain.part import HOST, Part, dial, every
from chain.paths import BUILD, ROOT
from chain.pilot import HIGH, LOW, MID, made, pulse, watch
from chain.settings import Settings

BINARY = BUILD / "edgetx/build/tgemu_radio"
LINK = {"Packet Rate": "packet_rate", "Switch Mode": "switch_mode", "Telem Ratio": "ratio", "Max Power": "max_power", "Dynamic": "dynamic"}
SB, SE = 1, 4
part = Part()


def adc(channel):
    """The voltage of a stick, 0 to 4095, that makes EdgeTX send this CRSF value."""
    return max(0, min(4095, round(2048 + 2 * pulse(channel))))


class Radio:
    def __init__(self):
        self.module: Any = None
        self.child: Any = None
        self.process: Any = None
        self.settings = Settings(self.to_module)
        self.changed_event = asyncio.Event()
        self.born = time.monotonic()
        self.heard = 0.0
        self.flight_armed = False
        self.sent = None
        self.pilot = made(
            part.set,
            self,
            part.say,
            float(part.set.get("arm_delay", 3.0)),
            float(part.set.get("hover_seconds", 10.0)),
            int(part.set.get("pilot_cycles", 0)),
        )

    def to_module(self, data):
        if self.module and not self.module.is_closing():
            self.module.write(data)

    def tell(self, *words):
        self.process.stdin.write((" ".join(map(str, words)) + "\n").encode())

    def sticks(self):
        if part.set.get("pilot"):
            channels = self.pilot.channels(time.monotonic())
        else:
            # Betaflight does not arm on a switch that was on at its first frame: off and on again until it does
            on = part.set.get("armed") and (self.flight_armed or (time.monotonic() - self.born) % 2.5 >= 0.4)
            channels = [MID, MID, LOW, MID, HIGH if on else LOW, LOW, LOW]
        roll, pitch, throttle, yaw, arm, _, mode = channels[:7]
        now = (adc(yaw), adc(throttle), adc(pitch), adc(roll)), arm > MID, mode > MID  # LH LV RV RH, stick mode 2
        if now != self.sent:
            self.sent = now
            self.tell("adc", *now[0])
            self.tell("switch", SE, 1 if now[1] else -1)
            self.tell("switch", SB, 1 if now[2] else -1)

    async def connected(self, reader, writer):
        self.child = writer
        while data := await reader.read(4096):
            self.to_module(data)
        writer.close()

    async def link(self):
        while True:
            reader, self.module = await dial(part.ports["bay_in"])
            buffer = bytearray()
            while data := await reader.read(4096):
                buffer += data
                for frame in crsf.frames(buffer):
                    if self.child and not self.child.is_closing():
                        self.child.write(frame)
                    self.got(frame)

    def got(self, frame):
        self.settings.got(frame)
        if frame[2] in crsf.FROM_DRONE:
            self.heard = time.monotonic()
        if frame[2] == crsf.MODE:
            self.flight_armed = not crsf.text(frame).endswith(("*", "!", "?"))
        if frame[2] == crsf.ATTITUDE and part.set.get("record_crsf_attitude"):
            pitch, roll, yaw = (round(math.degrees(a), 3) for a in crsf.attitude(frame))
            part.say(ev="crsf_attitude", t=round(time.monotonic() - part.set["start"], 5), roll=roll, pitch=pitch, yaw=yaw)
        if frame[2] == crsf.GPS and part.set.get("record_crsf_gps"):
            part.say(ev="crsf_gps", t=round(time.monotonic() - part.set["start"], 5), **crsf.position(frame))

    async def keep_settings(self):
        while True:
            try:
                part.say(ev="module", name=await self.settings.load())
                break
            except TimeoutError:
                continue
        while True:
            self.changed_event.clear()
            for name, key in LINK.items():
                if key not in part.set or name not in self.settings.known:
                    continue
                try:
                    part.say(ev="setting", name=name, value=await self.settings.put(name, part.set[key]))
                except (TimeoutError, ValueError) as error:
                    part.say(ev="trouble", text=str(error))
            await self.changed_event.wait()

    async def start(self):
        if not BINARY.exists():
            sys.exit(f"no {BINARY}: ./tgemu setup edgetx")
        folder = pathlib.Path(part.folder) / "radio"
        if not folder.exists():  # switched on again: the radio keeps its settings
            shutil.copytree(ROOT / "parts/edgetx/settings", folder / "settings")
            (folder / "sd").mkdir()
        server = await asyncio.start_server(self.connected, HOST, 0)
        port = server.sockets[0].getsockname()[1]
        self.process = await asyncio.create_subprocess_exec(
            BINARY,
            folder / "sd",
            folder / "settings",
            str(port),
            folder / "screen",
            stdin=asyncio.subprocess.PIPE,
            stdout=sys.stderr,
            stderr=sys.stderr,
            env={**os.environ, "TGEMU_USB": f"{HOST}:{part.ports['usb']}"},
            preexec_fn=lambda: child.libc.prctl(1, 9),
        )
        return server

    async def ended(self):
        raise SystemExit(f"EdgeTX ended: {await self.process.wait()}")

    def changed(self, new):
        if set(new) & set(LINK.values()):
            self.changed_event.set()
        if "radio" in new:
            self.tell(*new["radio"])


async def main():
    radio = Radio()
    server = await radio.start()
    part.changed = radio.changed
    jobs = [radio.link(), radio.keep_settings(), radio.ended(), every(0.02, radio.sticks), server.serve_forever()]
    if part.set.get("pilot"):
        jobs.append(watch(part, radio.pilot))
    await asyncio.gather(*jobs)


part.run(main)
