# SPDX-License-Identifier: AGPL-3.0-or-later
"""When the Wi-Fi stands still: stalls that delay and lose nothing. What waits goes out in order when one ends.

Fitted to one home's 5 GHz mesh on one evening, 7 minutes of captures (docs/wifi.md). An example of a bad evening, not what Wi-Fi is like.
"""

import bisect
import math
import random

WAYS = ("there", "back")  # to the goggles, and from them
# [stalls a minute, their median in ms, the spread (sigma) of their logarithm]
PRESETS = {"calm": (60, 3.5, 0.7), "bad": (1300, 2.5, 1.17)}
LONGEST_MS = 600
# From one start to the next, in shares of the mean: most come close together, one in fourteen after a longer pause. This makes the bunches.
CLOSE, CLOSE_SPREAD, PAUSE, PAUSE_SPREAD, PAUSES = 0.18, 0.45, 1.04, 2.2, 0.07
SHARED = 0.46  # of the stalls on the way there, those that hold up the way back too
BACK_LONGER = 4.0  # the others on the way back, against those on the way there


def parse(value):
    """calm, bad, or [a minute, median ms, spread], also as "1000,3,1.2". None and "none": no stalls."""
    if value is None or value == "none":
        return None
    if isinstance(value, str) and value in PRESETS:
        return PRESETS[value]
    if isinstance(value, str):
        value = value.replace("/", ",").split(",")
    try:
        rate, median, spread = (float(one) for one in value)
    except (TypeError, ValueError):
        raise ValueError(f"wifi_stalls is {', '.join(PRESETS)} or [a minute, median ms, spread], not {value}") from None
    if rate < 0 or median <= 0 or spread < 0:
        raise ValueError(f"wifi_stalls: {value} has a number below 0")
    return (rate, median, spread) if rate else None


class Stalls:
    """`end(way, t)`: when what is ready at `t` can go. The same seed gives the same stalls, whoever asks and how often.

    once: [(start, ms), ...], stalls of a chosen length at a chosen time, on both ways."""

    def __init__(self, what, seed=1, start=0.0, once=()):
        self.what = parse(what)
        self.random = random.Random(seed)
        self.known = start  # all that begin before this are in `spans`
        self.spans = {way: ([], []) for way in WAYS}  # starts and ends; they do not overlap
        self.once = sorted((at, at + ms / 1e3) for at, ms in once)
        self.next = dict.fromkeys(WAYS, start)
        if self.what:
            for way in WAYS:
                self.next[way] += self._gap()

    def _gap(self):
        assert self.what
        middle, spread = (PAUSE, PAUSE_SPREAD) if self.random.random() < PAUSES else (CLOSE, CLOSE_SPREAD)
        return 60 / self.what[0] * middle * math.exp(self.random.gauss(0, spread))

    def _length(self, longer=1.0):
        assert self.what
        return min(LONGEST_MS, longer * self.what[1] * math.exp(self.random.gauss(0, self.what[2]))) / 1e3

    def _upto(self, t):
        """Makes the stalls up to `t`, always in steps of a second: how they are asked for must not change them."""
        while self.known <= t:
            self.known += 1.0
            new = {way: [] for way in WAYS}
            while self.what and self.next["there"] < self.known:
                at = self.next["there"]
                span = (at, at + self._length())
                new["there"].append(span)
                if self.random.random() < SHARED:
                    new["back"].append(span)
                self.next["there"] += self._gap()
            while self.what and self.next["back"] < self.known:
                at = self.next["back"]
                length = self._length(BACK_LONGER)
                if self.random.random() >= SHARED:
                    new["back"].append((at, at + length))
                self.next["back"] += self._gap()
            while self.once and self.once[0][0] < self.known:
                span = self.once.pop(0)
                for way in WAYS:
                    new[way].append(span)
            for way in WAYS:
                self._add(way, sorted(new[way]))

    def _add(self, way, spans):
        starts, ends = self.spans[way]
        for start, end in spans:
            if ends and start <= ends[-1]:
                ends[-1] = max(ends[-1], end)
                continue
            starts.append(start)
            ends.append(end)

    def end(self, way, t):
        self._upto(t)
        starts, ends = self.spans[way]
        at = bisect.bisect_right(starts, t) - 1
        if at < 0 or ends[at] <= t:
            return t
        while self.known <= ends[at]:  # one that begins before this one ends makes it longer
            self._upto(ends[at])
        return ends[at]
