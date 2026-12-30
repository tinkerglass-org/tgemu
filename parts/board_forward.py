# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the ESP32 board: every telemetry packet from USB becomes one UDP datagram for the goggles."""

import asyncio

from chain import crsf
from chain.part import HOST, Part, dial, udp

part = Part()


async def main():
    out = await udp()
    while True:
        reader, writer = await dial(part.ports["usb_in"])  # the port closes when nobody holds the writer
        await asyncio.sleep(0.5)
        writer.write(b"screen\n")
        await writer.drain()
        buffer = bytearray()
        while data := await reader.read(4096):
            buffer += data
            for kind, payload, _ in crsf.packets(buffer):
                if kind == crsf.TELEMETRY and crsf.is_frame(payload):
                    out.sendto(payload, (HOST, part.ports["wifi_in"]))
        writer.close()
        await asyncio.sleep(0.1)


part.run(main)
