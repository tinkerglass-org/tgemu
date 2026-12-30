# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the made-up flights start, and metres around it."""

import math

HOME = (36.0198, -75.6687, 5.0)  # where the first powered flight was
DEGREE = 6371000 * math.pi / 180  # metres


def degrees(east, north):
    """Latitude and longitude that many metres away, as differences."""
    return north / DEGREE, east / DEGREE / math.cos(math.radians(HOME[0]))


def metres(lat, lon):
    """East and north of home."""
    return (lon - HOME[1]) * DEGREE * math.cos(math.radians(HOME[0])), (lat - HOME[0]) * DEGREE
