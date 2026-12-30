# SPDX-License-Identifier: AGPL-3.0-or-later
"""The drone's height over the takeoff spot in half seconds, for the page's timeline: live as it grows, stored all at once."""

BIN = 0.5


class Story:
    """Bins: [time, metres]."""

    def __init__(self):
        self.bins, self.ground, self.new = [], None, []

    def take(self, e):
        if e.get("ev") != "truth":
            return
        self.ground = e["alt"] if self.ground is None else self.ground
        at = int(e["t"] / BIN) * BIN
        if not self.bins or at > self.bins[-1][0]:
            self.bins.append([at, round(e["alt"] - self.ground, 1)])
            self.new.append(self.bins[-1])

    def due(self):
        """The bins since the last call."""
        new, self.new = self.new, []
        return new


def marks(bins, armed, cuts):
    """The moments worth looking at: [time, what, words]."""
    out = [[armed, "armed", "Armed"]] if armed is not None else []
    if bins:
        at, height = max(bins, key=lambda b: b[1])
        if height > 1:
            out.append([at, "highest", f"Highest, {height:.0f} m"])
    return sorted(out + cuts)
