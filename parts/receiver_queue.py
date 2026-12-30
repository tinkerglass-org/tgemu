# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the ELRS receiver: one waiting frame of each type, 5 bytes in each telemetry packet at 500 Hz.

RXOTAConnector.cpp for the queue. A frame goes over the air in one piece when its last packet would have left.
"""

import asyncio
import math

from chain import crsf
from chain.part import HOST, Part, dial, udp

part = Part()
waiting = {}
fc = None


def down(data):
    if fc and not fc.is_closing():
        fc.write(bytes([0xC8]) + data[1:] if crsf.is_frame(data) else data)


async def air():
    out = await udp(down, part.ports["air_receiver"])
    while True:
        slot = int(part.set.get("ratio", "1:8").split(":")[1]) / 500
        if not waiting:
            await asyncio.sleep(slot)
            continue
        data = waiting.pop(next(iter(waiting)))
        await asyncio.sleep(slot * math.ceil(len(data) / 5))
        out.sendto(data, (HOST, part.ports["air_down"]))


async def uart():
    global fc
    while True:
        reader, fc = await dial(part.ports["uart_in"])
        buffer = bytearray()
        while data := await reader.read(4096):
            buffer += data
            for frame in crsf.frames(buffer):
                if frame[2] != crsf.HEARTBEAT:
                    waiting[frame[2]] = frame


async def main():
    await asyncio.gather(air(), uart())


part.run(main)
