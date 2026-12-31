# SPDX-License-Identifier: AGPL-3.0-or-later
"""A 5 GHz channel in virtual time: what one sends goes out in aggregates, and both ways share the air.

802.11ac, 80 MHz, one stream, MCS 9 with the short guard interval: 433 Mbit/s, what a real pair showed at about -40 dBm. No other signal was
measured, so there is no table by distance. PACKETS is chosen so that a full channel carries what TCP measured there, 240 to 310 Mbit/s.
"""

import collections
import random

from chain.stalls import WAYS

RATE = 433.3e6
MTU = 1460  # bytes of TCP in a packet
OVERHEAD = 28 + 8 + 40 + 4  # MAC and FCS, LLC, IP and TCP, delimiter
PACKETS = 32
DIFS, SLOT, WINDOW = 34e-6, 9e-6, 15
PREAMBLE, ANSWER = 40e-6, 16e-6 + 32e-6
FIXED = 0.3e-3  # drivers and the cable behind the access point (guess)
JITTER_MS = 1.0  # mean of an exponential: between stalls a real delay stays within -0.9 and +1.7 ms of its median (p10, p90)


def airtime(size, packets):
    """One aggregate with its turn on the air, without the backoff."""
    return DIFS + PREAMBLE + 8 * (size + OVERHEAD * packets) / RATE + ANSWER


class Channel:
    """`put` what is ready, `step` up to now, and get what arrives and when. Nothing is lost and each way keeps its order."""

    def __init__(self, stalls, seed=1, jitter_ms=JITTER_MS):
        self.stalls, self.jitter = stalls, jitter_ms / 1e3
        self.random = random.Random(seed)
        self.queue = {way: collections.deque() for way in WAYS}
        self.waiting = dict.fromkeys(WAYS, 0)  # bytes
        self.free = 0.0
        self.last = dict.fromkeys(WAYS, 0.0)

    def put(self, way, at, data):
        for start in range(0, len(data), MTU):
            self.queue[way].append((at, data[start : start + MTU]))
        self.waiting[way] += len(data)

    def next(self):
        """(when, way) of the next aggregate, or None. Of two that are ready the one goes that waited longer."""
        ready = [(self.stalls.end(way, max(self.free, queue[0][0])), queue[0][0], way) for way, queue in self.queue.items() if queue]
        return min(ready)[::2] if ready else None

    def step(self, now):
        """[(when it arrives, way, bytes), ...] of all that goes on the air until `now`."""
        out = []
        while (turn := self.next()) and turn[0] <= now:
            start, way = turn
            queue, packets = self.queue[way], []
            while queue and len(packets) < PACKETS and queue[0][0] <= start:
                packets.append(queue.popleft()[1])
            data = b"".join(packets)
            self.waiting[way] -= len(data)
            end = start + airtime(len(data), len(packets)) + self.random.randrange(WINDOW + 1) * SLOT
            # TCP answers every second packet; those take their own turn
            answers = (len(packets) + 1) // 2
            self.free = end + airtime(0, answers)
            jitter = self.random.expovariate(1 / self.jitter) if self.jitter else 0.0
            self.last[way] = max(self.last[way], end + FIXED + jitter)
            out.append((self.last[way], way, data))
        return out
