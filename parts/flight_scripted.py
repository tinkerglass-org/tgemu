# SPDX-License-Identifier: AGPL-3.0-or-later
"""A made-up flight: 8 s armed on the ground, up from home, a figure of eight, down where it is when disarmed.

Sends Betaflight SITL's own fdm_packet (sitl target.h, virtual GPS form) 200 times a second, and the truth for the log.
"""

import asyncio
import json
import math
import struct
import time

from chain.field import HOME
from chain.part import HOST, Part, every, udp

WIDE, LONG, HIGH, LAP = 90.0, 160.0, 30.0, 75.0
G, STEP = 9.80665, 0.005
WAIT = 8.0  # s: the link and the goggles are there before it leaves home
part = Part()


def offset(phase):
    """East and north of home in metres, for a phase in radians that starts and ends over home."""
    return LONG * math.sin(phase), WIDE * math.sin(2 * phase)


class Flight:
    def __init__(self):
        self.phase = self.pace = self.height = self.yaw = self.bank = self.pitch = 0.0
        self.velocity = (0.0, 0.0)
        self.armed_for = 0.0

    def step(self):
        self.armed_for = self.armed_for + STEP if part.set.get("armed") else 0.0
        armed = self.armed_for > WAIT
        self.height += ((HIGH + 6 * math.sin(3 * self.phase) if armed else 0) - self.height) * STEP / 1.5
        want = 1.0 if armed and self.height > 5 else 0.0
        self.pace += (want - self.pace) * STEP / 1.2
        self.phase += self.pace * 2 * math.pi / LAP * STEP
        (e0, n0), (e1, n1) = offset(self.phase - 0.001), offset(self.phase + 0.001)
        rate = self.pace * 2 * math.pi / LAP / 0.002
        was, self.velocity = self.velocity, ((e1 - e0) * rate, (n1 - n0) * rate)
        push = [(now - before) / STEP for now, before in zip(self.velocity, was, strict=True)]
        speed = math.hypot(*self.velocity)
        if speed > 1:
            self.yaw = math.atan2(*self.velocity)
        side = push[0] * math.cos(self.yaw) - push[1] * math.sin(self.yaw)
        ahead = push[0] * math.sin(self.yaw) + push[1] * math.cos(self.yaw)
        self.bank += (math.atan2(side, G) - self.bank) * STEP / 0.15
        self.pitch += (-math.atan2(ahead + 0.02 * speed * speed, G) - self.pitch) * STEP / 0.15

    def place(self):
        east, north = offset(self.phase)
        lat = HOME[0] + math.degrees(north / 6371008.8)
        return lat, HOME[1] + math.degrees(east / 6371008.8 / math.cos(math.radians(HOME[0]))), HOME[2] + self.height

    def quaternion(self):
        cr, sr = math.cos(self.bank / 2), math.sin(self.bank / 2)
        cp, sp = math.cos(self.pitch / 2), math.sin(self.pitch / 2)
        cy, sy = math.cos(self.yaw / 2), math.sin(self.yaw / 2)
        return (cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy)

    def packet(self):
        lat, lon, alt = self.place()
        pressure = 101325 * (1 - 2.25577e-5 * alt) ** 5.25588
        return struct.pack(
            "<18d", time.monotonic() - part.set["start"], 0, 0, 0, 0, 0, -G, *self.quaternion(), *self.velocity, 0, lon, lat, alt, pressure
        )

    def truth(self):
        lat, lon, alt = self.place()
        return json.dumps(
            {
                "lat": round(lat, 7),
                "lon": round(lon, 7),
                "alt": round(alt, 2),
                "home": HOME[:2],
                "yaw": round(self.yaw, 4),
                "armed": bool(part.set.get("armed")),
            }
        ).encode()


async def main():
    out, flight, ticks = await udp(), Flight(), 0

    def tick():
        nonlocal ticks
        flight.step()
        packet = flight.packet()
        for to in ("fdm", "sight"):
            out.sendto(packet, (HOST, part.ports[to]))
        if ticks % 20 == 0:
            out.sendto(flight.truth(), (HOST, part.ports["truth"]))
        ticks += 1

    await asyncio.gather(every(STEP, tick))


part.run(main)
