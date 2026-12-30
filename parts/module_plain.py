# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the radio's ELRS module: telemetry out as it comes, sticks on every tenth time, link reports."""

import asyncio
import time

from chain import crsf
from chain.part import HOST, Part, every, udp

part = Part()
radio = None
heard = []


def to_radio(data):
    if radio and not radio.is_closing():
        radio.write(data)


def from_air(data):
    heard.append(time.monotonic())
    to_radio(data)


def report():
    while heard and heard[0] < time.monotonic() - 1:
        heard.pop(0)
    up = 100 if heard else 0
    to_radio(crsf.frame(crsf.LINK, crsf.link(up, up)[3:-1]))


async def main():
    out = await udp(from_air, part.ports["air_module"])

    async def called(reader, writer):
        global radio
        radio, buffer, count = writer, bytearray(), 0
        while data := await reader.read(4096):
            buffer += data
            for frame in crsf.frames(buffer):
                count += frame[2] == crsf.RC
                if frame[2] == crsf.RC and count % 10 == 0:
                    out.sendto(frame, (HOST, part.ports["air_up"]))

    server = await asyncio.start_server(called, HOST, part.ports["bay"])  # noqa: F841 closes when nobody holds it
    await every(0.25, report)


part.run(main)
