# SPDX-License-Identifier: AGPL-3.0-or-later
"""A real flight from a blackbox log: SITL gets what the real sensors gave, the camera what was true (./tgemu replay add).

It stands on the ground until SITL's motors start, then plays the log from there: blackbox logs begin with the arming. Motors move nothing.
Settings: log (a name of ./tgemu replay list). The packets are in the frames of the SITL_HARNESS_FRAMES build, as flight_quad's;
the quaternion in them only makes the compass: sitl.c turns its earth field with it, and here it is the turn that gives the
recorded field.
"""

import json
import math
import struct
import time

import numpy as np

from chain.field import HOME, degrees
from chain.part import HOST, Part, every, udp
from replay.pack import PACKED

G = 9.80665
HZ = 250
STALL = 0.03  # s without a packet, ours or SITL's, that goes into the log: turning drones lose their attitude in one
STILL = 1.0  # s from the log's start whose means it stands with
LIMIT = math.radians(1900)  # the gyro ends at 2000 deg/s
part = Part()


class Flight:
    def __init__(self):
        name = part.set["log"]
        self.log = dict(np.load(PACKED / f"{name}.npz"))
        self.hz = round(1 / (self.log["t"][1] - self.log["t"][0]))
        self.turned = np.vstack([np.zeros(3), np.cumsum(self.log["gyro"], 0) / self.hz])
        self.given, self.rate, self.last = np.zeros(3), np.zeros(3), None
        still = slice(0, round(STILL * self.hz))
        self.standing = {"gyro": np.zeros(3), "acc": self.log["acc"][still].mean(0), "field": self.log["standing"], "baro": 0.0}
        self.began = None  # the run's clock when the log began to play
        self.k = self.gps = 0
        self.last_gps = -1.0
        self.over = False
        self.heard = None

    def stall(self, who, since, now):
        if since is not None and now - since > STALL and self.began is not None and not self.over:
            part.say(ev="stall", who=who, ms=round((now - since) * 1000), at=round(now - self.began, 2))

    def got_motor(self, data):
        now = time.monotonic() - part.set["start"]
        self.stall("betaflight", self.heard, now)
        self.heard = now
        if self.began is None and len(data) >= 16 and max(struct.unpack("<4f", data[:16])) > 0.02:
            self.began = time.monotonic() - part.set["start"]
            part.say(ev="replay", log=part.set["log"], began=round(self.began, 4))

    def step(self, now):
        """The log at now. SITL turns at the last rate it got until the next comes, however late: each rate also makes good what the
        last one turned too much or too little, or every stall of this computer would leave a degree or two behind."""
        if self.began is None:
            return self.standing
        self.stall("flight", self.last, now)
        if self.last is not None:
            self.given = self.given + self.rate * (now - self.last)
        self.last = now
        want = np.minimum((now + 1 / HZ - self.began) * self.hz, len(self.turned) - 1)
        self.rate = np.clip((self.turned[int(want)] - self.given) * HZ, -LIMIT, LIMIT)
        to = min(int((now - self.began) * self.hz), len(self.log["t"]) - 1)
        self.over = to == len(self.log["t"]) - 1
        got = slice(self.k, to) if to > self.k else slice(to, to + 1)
        self.k = to
        return {"gyro": self.rate, "acc": self.log["acc"][got].mean(0), "field": self.log["field"][to], "baro": self.log["baro"][to]}

    def report(self, now):
        """A GPS report that is due now: north, west, up and its velocity. On the ground ten a second from the takeoff spot."""
        if self.began is None:
            if now - self.last_gps < 0.1:
                return None
            self.last_gps = now
            return np.zeros(3), np.zeros(3)
        due = self.gps
        while self.gps < len(self.log["gps_t"]) and self.log["gps_t"][self.gps] <= now - self.began:
            self.gps += 1
        return (self.log["gps_pos"][self.gps - 1], self.log["gps_vel"][self.gps - 1]) if self.gps > due else None

    def fdm(self, now):
        s, report = self.step(now), self.report(now)
        lon = lat = 999.0  # out of range: SITL skips the GPS update
        vel = np.zeros(3)
        if report:
            pos, vel = report
            dlat, dlon = degrees(-pos[1], pos[0])
            lat, lon = HOME[0] - dlat, HOME[1] - dlon  # it mirrors them about the first one
        q = harness_frame(s["field"])
        g, a = s["gyro"], s["acc"]
        return struct.pack("<18d", now, g[0], -g[1], g[2], *-a, *q, -vel[1], vel[0], vel[2], lon, lat, HOME[2] + s["baro"], 101325.0)

    def sight(self, now):
        k = self.k if self.began is not None else 0
        w, x, y, z = self.log["true"][k]
        north, west, up = self.log["pos"][k]
        dlat, dlon = degrees(-west, north)
        v = self.log["vel"][k]
        return struct.pack(
            "<18d",
            now,
            0,
            0,
            0,
            0,
            0,
            -G,
            w,
            x,
            -y,
            -z,
            -v[1],
            v[0],
            v[2],
            HOME[1] + dlon,
            HOME[0] + dlat,
            HOME[2] + max(up, 0.0),
            101325.0,
        )

    def truth(self):
        k = self.k if self.began is not None else 0
        w, x, y, z = self.log["true"][k]
        north, west, up = self.log["pos"][k]
        dlat, dlon = degrees(-west, north)
        return json.dumps(
            {
                "lat": round(HOME[0] + dlat, 7),
                "lon": round(HOME[1] + dlon, 7),
                "alt": round(HOME[2] + max(up, 0.0), 2),
                "home": HOME[:2],
                "yaw": round(-math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z)), 4),
                "armed": self.began is not None,
                "roll": round(math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y)), 4),
                "pitch": round(math.asin(max(-1, min(1, 2 * (w * y - x * z)))), 4),
                "over": self.over,
            }
        ).encode()


def harness_frame(q):
    """What sitlGazeboAttitudeQuat() of that build turns back into q (body to world, north west up)."""
    k = math.sqrt(0.5)
    w, x, y, z = q
    # att = k (mW - mZ, mX - mY, mY + mX, mZ + mW), and m is the packet's with y and z turned round
    mw, mx, my, mz = k * (w + z), k * (x + y), k * (y - x), k * (z - w)
    return mw, mx, -my, -mz


async def main():
    flight = Flight()
    out, truth_out = await udp(), await udp()
    await udp(flight.got_motor, part.ports["motor"])
    ticks = 0

    def tick():
        nonlocal ticks
        now = time.monotonic() - part.set["start"]
        out.sendto(flight.fdm(now), (HOST, part.ports["fdm"]))
        out.sendto(flight.sight(now), (HOST, part.ports["sight"]))
        if ticks % (HZ // 10) == 0:
            truth_out.sendto(flight.truth(), (HOST, part.ports["truth"]))
        ticks += 1

    await every(1 / HZ, tick)


part.run(main)
