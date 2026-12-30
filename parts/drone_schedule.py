# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for Betaflight: its telemetry schedule and frame formats, fed by the flight's fdm_packet.

Settings: gps (False: there is none, as in most analog drones), fix (False: it talks
but has no position, and hears `searching` satellites), sats, gps_hz, and which
sensors are there: baro, vario, height, battery. errors: the size of its slow errors, 1 for those in Senses. The sticks
arm it.
"""

import asyncio
import collections
import math
import random
import struct
import time
from typing import Any

from chain import crsf
from chain.field import degrees
from chain.part import HOST, Part, every, udp
from chain.schedule import TASK, Schedule

part = Part()
SENSORS = ("baro", "vario", "height", "battery")
GPS_LATE = 0.12  # s, a receiver's own
HEADING_OFF = math.radians(40)  # Betaflight without a compass: its north is where it was switched on


class Senses:
    """Slow errors: lean 1 degree over 8 s, heading 2 degrees over 20 s, place 1 m over 25 s (rms and time constant)."""

    WHAT = {"pitch": (math.radians(1), 8), "roll": (math.radians(1), 8), "yaw": (math.radians(2), 20), "east": (1, 25), "north": (1, 25)}

    def __init__(self, scale):
        self.scale = scale
        self.random, self.at = random.Random(part.set.get("seed", 1)), 0.0
        self.off = {name: self.random.gauss(0, size) * scale for name, (size, _) in self.WHAT.items()}

    def step(self, t, dt=0.02):
        """The same at the same moment of every flight with this seed, however busy the computer is."""
        while self.at < t:
            self.at += dt
            for name, (size, slow) in self.WHAT.items():
                self.off[name] += -self.off[name] * dt / slow + math.sqrt(2 * dt / slow) * size * self.scale * self.random.gauss(0, 1)


def s16(value):
    return max(-32768, min(32767, round(value)))


class Drone:
    def __init__(self):
        self.schedule = Schedule(**{k: part.set[k] for k in SENSORS if k in part.set})
        self.fdm: Any = None
        self.past = collections.deque(maxlen=60)
        self.senses = Senses(part.set.get("errors", 0))
        self.waiting = None  # made in one run of the task, sent in the next
        self.port: Any = None
        self.armed, self.sticks_at = False, 0.0
        self.used = 0.0
        self.fix, self.fix_due = None, 0.0
        self.solution: Any = None
        self.climb, self.height_at = 0.0, 0.0
        self.height: Any = None

    def got_fdm(self, data):
        self.fdm = struct.unpack("<18d", data[:144])
        self.past.append(self.fdm)

    def angles(self):
        w, x, y, z = self.fdm[7:11]
        roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
        pitch = math.asin(max(-1, min(1, 2 * (w * y - z * x))))
        yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
        off = self.senses.off
        if self.senses.scale:
            yaw += HEADING_OFF
        # Betaflight's pitch, and with it CRSF's, is positive nose down (imu.c, imuUpdateEulerAngles)
        return -pitch + off["pitch"], roll + off["roll"], math.remainder(yaw + off["yaw"], 2 * math.pi)

    def gps(self, now):
        if now < self.fix_due or not part.set.get("gps", True):
            return
        self.fix_due = max(self.fix_due + 1 / part.set.get("gps_hz", 10), now)
        self.fix = round(now * 1000)
        if part.set.get("fix", True):
            was = next((f for f in self.past if f[0] >= self.fdm[0] - GPS_LATE), self.fdm) if self.senses.scale else self.fdm
            lon, lat, alt = was[14:17]
            east, north = was[11:13]
            off_lat, off_lon = degrees(self.senses.off["east"] + random.gauss(0, 0.03), self.senses.off["north"] + random.gauss(0, 0.03))
            self.solution = (
                lat + off_lat,
                lon + off_lon,
                alt,
                math.hypot(east, north),
                math.degrees(math.atan2(east, north)) % 360,
                part.set.get("sats", 14),
            )
        else:
            self.solution = (0, 0, 0, 0, 0, part.set.get("searching", 0))

    def baro(self, now):
        height = 44330.8 * (1 - (self.fdm[17] / 101325) ** 0.190263)
        if self.height is not None and now > self.height_at:
            self.climb += ((height - self.height) / (now - self.height_at) - self.climb) * 0.02
        self.height, self.height_at = height, now

    def make(self, kind, now):
        if kind == crsf.ATTITUDE:  # Betaflight keeps whole tenths of a degree
            tenths = [round(math.degrees(a) * 10) for a in self.angles()]
            return struct.pack(">hhh", *(s16(math.radians(t / 10) * 1e4) for t in tenths))
        if kind == crsf.GPS:
            lat, lon, alt, speed, course, sats = self.solution
            return struct.pack(
                ">iiHHHB", round(lat * 1e7), round(lon * 1e7), round(speed * 36), round(course * 100), round(alt) + 1000, sats
            )
        if kind == crsf.BATTERY:
            volts, amps = 16.6 - self.used / 1300 * 2.4 + random.gauss(0, 0.03), 18 if self.armed else 0.7
            return (
                struct.pack(">HH", round(volts * 10), max(0, round((amps + random.gauss(0, 0.2)) * 10)))
                + round(self.used).to_bytes(3, "big")
                + bytes([max(0, 100 - round(self.used / 13))])
            )
        if kind == crsf.BARO_ALT:
            climb = round(math.copysign(math.log(abs(self.climb) + 1) / 0.026, self.climb))
            return struct.pack(">Hb", round(self.height * 10) + 10000, max(-128, min(127, climb)))
        if kind == crsf.BARO:
            return struct.pack(">ii", round(self.fdm[17] + random.gauss(0, 2)), 3150)
        if kind == crsf.VARIO:
            return struct.pack(">h", s16(self.climb * 100))
        if kind == crsf.MODE:
            lost = now - self.sticks_at > 1.5
            return (b"!FS!" if lost else b"ACRO") + (b"" if self.armed or lost else b"*") + b"\0"
        if kind == crsf.GPS_TIME:
            t = time.gmtime()
            return struct.pack(">hBBBBBH", *t[:6], 0)
        return struct.pack(">H", 0xC8)

    def task(self):
        if not self.fdm:
            return
        now = time.monotonic()
        self.gps(now)
        self.senses.step(self.fdm[0])
        self.baro(now)
        self.used += (18 if self.armed else 0.7) * TASK / 3.6
        if self.waiting:
            if self.port and not self.port.is_closing():
                self.port.write(self.waiting)
            self.waiting = None
        kind = self.schedule.due(now, self.fix, self.armed)
        if kind is not None:
            self.waiting = crsf.frame(kind, self.make(kind, now))

    async def receiver(self, reader, writer):
        self.port, buffer = writer, bytearray()
        while data := await reader.read(4096):
            buffer += data
            for frame in crsf.frames(buffer):
                if frame[2] == crsf.RC:
                    self.armed = crsf.rc_channels(frame)[4] > 1000
                    self.sticks_at = time.monotonic()


async def main():
    drone = Drone()
    await udp(drone.got_fdm, part.ports["fdm"])
    server = await asyncio.start_server(drone.receiver, HOST, part.ports["uart"])  # noqa: F841 closes when nobody holds it
    await every(TASK, drone.task)


part.run(main)
