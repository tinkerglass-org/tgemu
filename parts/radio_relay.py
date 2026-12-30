# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the TX15: sticks 500 times a second, the module's settings, and our relay to the USB port.

The relay as in edgetx-one-link: these six types, one place for each, the newest wins, older than 100 ms is dropped
(telemetry/crsf_relay.cpp), and a STATE packet every 200 ms (cli.cpp).
"""

import asyncio
import struct
import time

from chain import crsf
from chain.part import HOST, Part, dial, every
from chain.settings import Settings

RELAYED = (crsf.ATTITUDE, crsf.GPS, crsf.MODE, crsf.LINK, crsf.BATTERY, crsf.BARO_ALT)
KEEP = 0.1
TIMING = 0x10
ALIVE = 0.5  # s: a module that was silent for longer started again
part = Part()
LINK = {"Packet Rate": "packet_rate", "Switch Mode": "switch_mode", "Telem Ratio": "ratio", "Max Power": "max_power", "Dynamic": "dynamic"}


class Radio:
    def __init__(self):
        self.module = self.board = None
        self.slots = {}
        self.heard = self.shift = self.alive = 0.0
        self.settings = Settings(self.to_module)
        self.changed = asyncio.Event()

    def to_module(self, data):
        if self.module and not self.module.is_closing():
            self.module.write(data)

    async def mixer(self):
        """Every 2 ms, moved by what the module asks for in its timing frames, as EdgeTX does (syncStatus)."""
        loop = asyncio.get_running_loop()
        due = loop.time()
        while True:
            self.sticks()
            shift, self.shift = max(-0.001, min(0.001, self.shift)), 0.0
            due = max(due + 0.002 + shift, loop.time() - 0.002)
            await asyncio.sleep(due - loop.time())

    def sticks(self):
        channels = [992, 992, 1500 if part.set.get("armed") else 172, 992] + [172] * 12
        channels[4] = 1811 if part.set.get("armed") else 172
        self.to_module(crsf.rc(channels))

    async def telemetry(self):
        while True:
            reader, self.module = await dial(part.ports["bay_in"])
            buffer = bytearray()
            while data := await reader.read(4096):
                buffer += data
                if time.monotonic() - self.alive > ALIVE:
                    self.to_module(crsf.model_id(0))
                self.alive = time.monotonic()
                for frame in crsf.frames(buffer):
                    self.settings.got(frame)
                    if frame[2] == crsf.HANDSET and frame[5] == TIMING:
                        self.shift = int.from_bytes(frame[10:14], "big", signed=True) / 1e7
                    if frame[2] in crsf.FROM_DRONE:
                        self.heard = time.monotonic()
                    if frame[2] in RELAYED:
                        self.slots[frame[2]] = (time.monotonic(), frame)

    def usb(self):
        for kind in RELAYED:
            at, frame = self.slots.pop(kind, (0, None))
            if frame and self.board and not self.board.is_closing() and time.monotonic() - at <= KEEP:
                self.board.write(crsf.packet(crsf.TELEMETRY, frame))

    def state(self):
        if self.board and not self.board.is_closing():
            armed = 1024 if part.set.get("armed") else -1024
            self.board.write(crsf.packet(crsf.STATE, struct.pack("<hBB", armed, time.monotonic() - self.heard < 1, 79)))

    async def plugged(self, reader, writer):
        self.board = writer
        while await reader.read(4096):
            pass

    async def keep_settings(self):
        """Reads the module's settings once, then writes those that differ from the scenario's."""
        while True:
            try:
                part.say(ev="module", name=await self.settings.load())
                break
            except TimeoutError:
                continue
        while True:
            self.changed.clear()
            for name, key in LINK.items():
                if key not in part.set or name not in self.settings.known:
                    continue
                try:
                    part.say(ev="setting", name=name, value=await self.settings.put(name, part.set[key]))
                except (TimeoutError, ValueError) as error:
                    part.say(ev="trouble", text=str(error))
            await self.changed.wait()


async def main():
    radio = Radio()
    part.changed = lambda new: radio.changed.set() if set(new) & set(LINK.values()) else None
    server = await asyncio.start_server(radio.plugged, HOST, part.ports["usb"])  # noqa: F841 closes when nobody holds it
    await asyncio.gather(radio.telemetry(), radio.mixer(), every(0.001, radio.usb), every(0.2, radio.state), radio.keep_settings())


part.run(main)
