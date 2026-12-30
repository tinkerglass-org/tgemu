# SPDX-License-Identifier: AGPL-3.0-or-later
"""One flight of a Betaflight blackbox log, decoded with blackbox_decode, in SI units.

Body axes are Betaflight's: x forward, y left, z up; world north, west, up in metres from the first GPS position.
The place where it was flown does not leave this file: everything behind it is in metres from there.
"""

import csv
import dataclasses
import math
import pathlib
import re
import subprocess
import tempfile

import numpy as np

from chain.paths import BUILD
from replay import rot

G = 9.80665
ACC_DELAY = 0.0082  # s, a PT2 at 25 Hz (acc_lpf_hz, acceleration_init.c)
DEGREE = 6371000 * math.pi / 180
DECODER = BUILD / "blackbox-tools/obj/blackbox_decode"
NEEDED = ("gyroUnfilt[0]", "accSmooth[0]", "imuQuaternion[0]", "magADC[0]", "baroAlt", "rcCommand[0]")
FIELDS = {
    "gyro": "gyroADC",
    "raw": "gyroUnfilt",
    "acc": "accSmooth",
    "q": "imuQuaternion",
    "mag": "magADC",
    "sticks": "rcCommand",
}


@dataclasses.dataclass
class Gps:
    t: np.ndarray  # when the measurement was made, on the log's clock, less an unknown constant delay (0 = the quickest frame)
    logged: np.ndarray  # when Betaflight had it
    pos: np.ndarray
    vel: np.ndarray
    sats: np.ndarray


@dataclasses.dataclass
class Flight:
    t: np.ndarray
    gyro: np.ndarray  # filtered, rad/s: what the attitude filter gets
    raw: np.ndarray  # not filtered
    acc: np.ndarray  # m/s2, specific force
    R: np.ndarray  # Betaflight's attitude, body to world
    sticks: np.ndarray
    baro: np.ndarray
    mag: np.ndarray
    gps: Gps


def table(path):
    with open(path) as file:
        rows = csv.reader(file)
        names = [re.sub(r" \(.*\)", "", c.strip()) for c in next(rows)]
        columns = list(zip(*(r for r in rows if len(r) == len(names)), strict=True))
    out = {}
    for name, column in zip(names, columns, strict=True):
        try:
            out[name] = np.array(column, float)
        except ValueError:
            out[name] = np.array([c.strip() for c in column])
    return out


def several(m, name):
    parts = [m[f"{name}[{i}]"] for i in range(4) if f"{name}[{i}]" in m]
    return np.stack(parts, 1) if parts else None


def header(bbl, name, default):
    with open(bbl, "rb") as file:
        found = re.search(rb"H %s:(\d+)" % name, file.read(1 << 16))
    return int(found[1]) if found else default


def decode(bbl, index):
    """{name: array} of the log with that number in the file."""
    if not DECODER.exists():
        raise SystemExit("blackbox_decode is not built: ./tgemu setup replay")
    if not bbl.exists():
        raise SystemExit(f"no log {bbl}")
    with tempfile.TemporaryDirectory() as work:
        subprocess.run([DECODER, "--index", str(index), "--output-dir", work, bbl], check=True, capture_output=True)
        folder = pathlib.Path(work)
        main = next(iter(sorted(folder.glob("*[0-9].csv"))), None)
        gps = next(iter(folder.glob("*.gps.csv")), None)
        if not main or not gps:
            raise SystemExit(f"{bbl.name}: log {index} is not there or has no GPS")
        rows, g = table(main), table(gps)
    if lacks := [name for name in NEEDED if name not in rows]:
        raise SystemExit(f"{bbl.name} lacks {', '.join(lacks)}: switch those fields on in Betaflight's blackbox settings")
    data = {key: v for key, name in FIELDS.items() if (v := several(rows, name)) is not None}
    return data | {
        "t": rows["time"] * 1e-6,
        "baro": rows["baroAlt"] / 100,
        "g_t": g["time"] * 1e-6,
        "g_ms": g["GPS_time"],
        "g_lat": g["GPS_coord[0]"],
        "g_lon": g["GPS_coord[1]"],
        "g_alt": g["GPS_altitude"] / 10,
        "g_vel": several(g, "GPS_velned") / 100,
        "g_sats": g["GPS_numSat"],
    }


def clock(logged, ms):
    """The receiver's own time on the log's clock: a line under all arrivals. Frames come up to 0.1 s late, none early."""
    own = (ms - ms[0]) / 1000
    late = logged - own
    slope = 0.0
    for _ in range(50):
        base = np.quantile((late - slope * own), 0.05)
        low = np.abs(late - slope * own - base) < 0.008
        new = np.polyfit(own[low], late[low], 1)[0]
        if abs(new - slope) < 1e-7:
            break
        slope = new
    return own * (1 + slope) + np.quantile(late - slope * own, 0.02)


def read(bbl, index=1):
    d = decode(bbl, index)
    q3 = d["q"] / 32767.0
    w = np.sqrt(np.clip(1 - (q3**2).sum(1), 0, 1))
    north = (d["g_lat"] - d["g_lat"][0]) * DEGREE
    west = -(d["g_lon"] - d["g_lon"][0]) * DEGREE * math.cos(math.radians(d["g_lat"][0]))
    n, e, down = d["g_vel"].T
    gps = Gps(
        clock(d["g_t"], d["g_ms"]),
        d["g_t"],
        np.stack([north, west, d["g_alt"] - d["g_alt"][0]], 1),
        np.stack([n, -e, -down], 1),
        d["g_sats"],
    )
    return Flight(
        t=d["t"],
        gyro=np.radians(d["gyro"]),
        raw=np.radians(d["raw"]),
        acc=d["acc"] * G / header(bbl, b"acc_1G", 2048),
        R=rot.matrix(np.column_stack([w, q3])),
        sticks=d["sticks"],
        baro=d["baro"],
        mag=d["mag"],
        gps=gps,
    )
