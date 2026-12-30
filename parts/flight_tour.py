# SPDX-License-Identifier: AGPL-3.0-or-later
"""A made-up flight with a quad's dynamics, over and over: out over fields with turns, back home, a hover that looks at home, an orbit.

The quad has thrust, drag, an attitude that lags, gusts. Settings: armed, seed, wait (seconds
armed on the ground). Sends what flight_scripted.py sends.
"""

import asyncio
import json
import math
import random
import struct
import time

from chain.field import HOME, degrees
from chain.part import HOST, Part, every, udp

G, DRAG, STEP, SEND = 9.80665, 0.30, 0.0025, 0.005
part = Part()


def wrap(a):
    return math.remainder(a, 2 * math.pi)


def times(a, b):
    w, x, y, z = a
    s, i, j, k = b
    return w * s - x * i - y * j - z * k, w * i + x * s + y * k - z * j, w * j - x * k + y * s + z * i, w * k + x * j - y * i + z * s


def turned(v):
    """A turn by the vector v, as a quaternion."""
    a = math.hypot(*v)
    k = math.sin(a / 2) / a if a > 1e-9 else 0.5
    return math.cos(a / 2), v[0] * k, v[1] * k, v[2] * k


def vector(q):
    if q[0] < 0:
        q = tuple(-c for c in q)
    s = math.hypot(*q[1:])
    k = 2 * math.atan2(s, q[0]) / s if s > 1e-9 else 2.0
    return [c * k for c in q[1:]]


class Quad:
    """Place and speed east, north, up; attitude and rates of the body, north east down."""

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.heading = self.random.uniform(-math.pi, math.pi)
        self.place, self.speed = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        self.q, self.rate, self.gust = turned((0, 0, self.heading)), [0.0] * 3, [0.0] * 3

    def fly(self, wish, heading, dt):
        """One step towards a speed and a heading."""
        push = [1.2 * (wish[0] - self.speed[0]), 1.2 * (wish[1] - self.speed[1])]
        hard = max(1, math.hypot(*push) / 8)
        thrust = [
            push[0] / hard + DRAG * self.speed[0],
            push[1] / hard + DRAG * self.speed[1],
            max(1.5 * (wish[2] - self.speed[2]) + DRAG * self.speed[2] + G, 2),
        ]
        self.heading += max(-3 * dt, min(3 * dt, wrap(heading - self.heading)))
        size = math.hypot(*thrust)
        # Down of the body against the thrust, seen with the nose over the heading
        c, s = math.cos(self.heading), math.sin(self.heading)
        ahead, right = (thrust[1] * c + thrust[0] * s) / size, (thrust[0] * c - thrust[1] * s) / size
        lean = math.atan2(math.hypot(ahead, right), thrust[2] / size)
        across = math.hypot(ahead, right) or 1
        want = times(turned((0, 0, self.heading)), turned((right / across * lean, -ahead / across * lean, 0)))
        q = self.q
        turn = [7 * c for c in vector(times((q[0], -q[1], -q[2], -q[3]), want))]
        hard = max(1, math.hypot(*turn) / 7)
        for i in range(3):
            self.gust[i] += -self.gust[i] * dt / 0.06 + math.sqrt(2 * dt / 0.06) * 0.03 * self.random.gauss(0, 1)
            self.rate[i] += (turn[i] / hard + self.gust[i] - self.rate[i]) * min(dt / 0.045, 1)
        q = times(q, turned([r * dt for r in self.rate]))
        size_q = math.hypot(*q)
        self.q = w, x, y, z = tuple(c / size_q for c in q)
        up = (-2 * (y * z - w * x) * size, -2 * (x * z + w * y) * size, (1 - 2 * (x * x + y * y)) * size)
        for i in range(3):
            self.speed[i] += (up[i] - DRAG * self.speed[i] - (G if i == 2 else 0)) * dt
            self.place[i] += self.speed[i] * dt
        self.land()

    def land(self):
        if self.place[2] > 0:
            return
        self.place[2], self.speed = 0.0, [0.0, 0.0, max(0.0, self.speed[2])]


class Tour:
    """What the pilot wants, leg after leg: (name, seconds or None for "until there")."""

    LEGS = (("out", None), ("out", None), ("out", None), ("home", None), ("hover", 12), ("orbit", 14), ("out", None), ("over home", None))

    def __init__(self, quad):
        self.quad, self.leg, self.since = quad, 0, 0.0
        self.aim = self.next_aim(0)

    def next_aim(self, n):
        r = self.quad.random
        if n == 0:
            a, far = self.quad.heading, 110
        else:  # mostly across to the other side, so that home comes into view again and again
            x, y, _ = self.quad.place
            a, far = math.atan2(-x, -y) + r.uniform(-1.3, 1.3), r.uniform(70, 170)
        return far * math.sin(a), far * math.cos(a), r.uniform(20, 45)

    def go_on(self):
        self.leg = self.leg + 1 if self.leg + 1 < len(self.LEGS) else 1
        self.since = 0.0
        name = self.LEGS[self.leg][0]
        if name == "out":
            self.aim = self.next_aim(self.leg)

    def wish(self, dt):
        name, seconds = self.LEGS[self.leg]
        self.since += dt
        x, y, z = self.quad.place
        home, away = math.atan2(-x, -y), math.hypot(x, y)
        if seconds and self.since > seconds:
            self.go_on()
        if name == "out":
            return self.toward(self.aim, 14, 17)
        if name == "home":
            return self.toward((0, 0, 14), 11, 42)
        if name == "over home":
            return self.toward((0, 0, 20), 12, 6)
        up = ((8 if name == "hover" else 12) - z) * 0.5
        if name == "hover":
            inward = max(-3, min(3, (away - 35) * 0.4))
            return (inward * math.sin(home), inward * math.cos(home), up), home + 0.7 * math.sin(self.since * 0.6)
        inward = max(-4, min(4, (away - 50) * 0.4))
        return (9 * math.cos(home) + inward * math.sin(home), -9 * math.sin(home) + inward * math.cos(home), up), home

    def toward(self, aim, speed, near):
        """Straight there, the nose along the way it moves; the next leg when it is near."""
        dx, dy = aim[0] - self.quad.place[0], aim[1] - self.quad.place[1]
        far = math.hypot(dx, dy)
        if far < near:
            self.go_on()
        far = far or 1
        v = self.quad.speed
        ahead = speed * dx / far, speed * dy / far
        up = max(-4, min(4, (aim[2] - self.quad.place[2]) * 0.6))
        return (*ahead, up), math.atan2(0.7 * v[0] + 0.3 * ahead[0], 0.7 * v[1] + 0.3 * ahead[1])


class Flight:
    def __init__(self):
        self.quad = Quad(part.set.get("seed", 1))
        self.tour, self.armed_for = None, 0.0

    def step(self, dt):
        self.armed_for = self.armed_for + dt if part.set.get("armed") else 0.0
        quad = self.quad
        if self.armed_for > part.set.get("wait", 3):
            self.tour = self.tour or Tour(quad)
            low = quad.place[2] < 8 and self.tour.leg == 0
            quad.fly(*(((0, 0, 4), quad.heading) if low else self.tour.wish(dt)), dt)
        elif quad.place[2] > 0:
            quad.fly((0, 0, -3), quad.heading, dt)
        else:
            quad.q, quad.speed, quad.rate = turned((0, 0, quad.heading)), [0.0] * 3, [0.0] * 3

    def where(self):
        lat, lon = degrees(*self.quad.place[:2])
        return HOME[0] + lat, HOME[1] + lon, HOME[2] + self.quad.place[2]

    def packet(self):
        lat, lon, alt = self.where()
        pressure = 101325 * (1 - 2.25577e-5 * alt) ** 5.25588
        return struct.pack(
            "<18d", time.monotonic() - part.set["start"], *self.quad.rate, 0, 0, -G, *self.quad.q, *self.quad.speed, lon, lat, alt, pressure
        )

    def truth(self):
        lat, lon, alt = self.where()
        w, x, y, z = self.quad.q
        yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
        return json.dumps(
            {
                "lat": round(lat, 7),
                "lon": round(lon, 7),
                "alt": round(alt, 2),
                "home": HOME[:2],
                "yaw": round(yaw, 4),
                "armed": bool(part.set.get("armed")),
                "leg": Tour.LEGS[self.tour.leg][0] if self.tour else "ground",
            }
        ).encode()


async def main():
    out, flight, ticks = await udp(), Flight(), 0

    def tick():
        nonlocal ticks
        for _ in range(round(SEND / STEP)):
            flight.step(STEP)
        packet = flight.packet()
        for to in ("fdm", "sight"):
            out.sendto(packet, (HOST, part.ports[to]))
        if ticks % 20 == 0:
            out.sendto(flight.truth(), (HOST, part.ports["truth"]))
        ticks += 1

    await asyncio.gather(every(SEND, tick))


part.run(main)
