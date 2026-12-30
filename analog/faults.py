# SPDX-License-Identifier: AGPL-3.0-or-later
"""What goes wrong around a picture that is good: a neighbour, a transmitter that goes off, PAL after NTSC, lost frames, clocks, light.

python -m analog.faults [WORD]     cases with WORD in their name; the drone goes to and fro at 300 m, 25 mW, about 24 dB over the noise
"""

import concurrent.futures
import sys

import numpy as np

from analog import fly, reach

SECONDS = 20
AT = 8.0  # when it happens
CASES = {
    "nothing": ("", []),
    # a second pilot: channel, power, and how far away
    "neighbour 37 MHz, 200 mW at 10 m": ("near_mhz=5732 near_mw=200 near_m=10", []),
    "neighbour 37 MHz, 25 mW at 60 m": ("near_mhz=5732 near_mw=25 near_m=60", []),
    "neighbour 20 MHz, 25 mW at 60 m": ("near_mhz=5715 near_mw=25 near_m=60", []),
    "neighbour 20 MHz, 25 mW at 10 m": ("near_mhz=5715 near_mw=25 near_m=10", []),
    "neighbour 15 MHz, 25 mW at 60 m": ("near_mhz=5710 near_mw=25 near_m=60", []),
    "neighbour 10 MHz, 25 mW at 300 m": ("near_mhz=5705 near_mw=25 near_m=300", []),
    "same channel, 25 mW at 600 m": ("near_mhz=5695 near_mw=25 near_m=600", []),
    "wifi beacons, -60 dBm": ("wifi_dbm=-60", []),
    "wifi beacons, -40 dBm": ("wifi_dbm=-40", []),
    "wifi data a tenth of the time, -60 dBm": ("wifi_dbm=-60 wifi_load=0.1", []),
    "off for 0.1 s": ("", [(AT, "on=0"), (AT + 0.1, "on=1")]),
    "off for 3 s": ("", [(AT, "on=0"), (AT + 3, "on=1")]),
    "PAL after NTSC": ("", [(AT, "standard=PAL")]),
    "NTSC after PAL": ("standard=PAL", [(AT, "standard=NTSC")]),
    "one frame lost a second": ("lose=1", []),
    "ten frames lost a second": ("lose=10", []),
    "a hundred frames lost a second": ("lose=100", []),
    "camera 100 ppm fast": ("ppm=-100", []),
    "camera 200 ppm slow": ("ppm=200", []),
    "camera 300 ppm slow": ("ppm=300", []),
    "camera warms up, 60 ppm in 12 s": ("ppm=-30", [(2 + i * 0.5, f"ppm={-30 + i * 2.5}") for i in range(24)]),
    "transmitter 1 MHz beside": ("error_khz=1000", []),
    "transmitter 2 MHz beside": ("error_khz=2000", []),
    "very dark": ("light=0.08 grain=1.2", []),
    "very bright": ("light=2.6", []),
    "dark and bright by turns": ("", [(2 + i, f"light={2.6 if i % 2 else 0.1}") for i in range(17)]),
    "no interlace": ("progressive=1", []),
}


def again(t, steady, since):
    """Seconds from `since` until ten pictures in a row are steady."""
    after = np.flatnonzero(t > since)
    for i in after:
        if len(steady[i : i + 10]) == 10 and steady[i : i + 10].all():
            return float(t[i] - since)
    return float("nan")


def one(name):
    air, events = CASES[name]
    other = {"kind": "pal", "reference": None} if "PAL" in name else {"reference": "ring-ref"}  # 288 rows: NTSC takes the upper 243
    if "PAL" in name and "standard" not in air:
        air = "standard=NTSC"
    folder = fly.run(
        "faults/" + name.replace(" ", "-").replace(",", ""),
        (),
        air,
        flight="ring.bin",
        seconds=SECONDS,
        events=events,
        **other,
        shots=(AT + 0.25, AT + 1, AT + 6),
    )
    r, steady, share = fly.judge(folder, settled=(1, AT - 0.5))
    if "PAL" in name:  # another camera's lines have other places: the decoder's own count of lines on time tells
        steady = r["on_time"] > 90
        share = 1 - r["on_time"] / 100
    whole = r["t"] > 1
    n = fly.numbers(r[whole], steady[whole], share[whole])
    since = events[-1][0] if "off" in name or "after" in name else None
    return n | {"back": again(r["t"], steady, since) if since else None, "pictures": int(whole.sum())}


def main():
    reach.ring()
    names = [n for n in CASES if not sys.argv[1:] or sys.argv[1] in n]
    if not (fly.OUT / "ring-ref/ref").exists():
        fly.run("ring-ref", (), fly.CLEAN, keep=True, threads=5, flight="ring.bin", seconds=SECONDS)
    with concurrent.futures.ThreadPoolExecutor(20) as pool:
        for name, n in zip(names, pool.map(one, names), strict=True):
            back = "" if n["back"] is None else f"  steady again after {n['back']:.2f} s"
            print(
                f"{name:40s} steady {n['steady'] * 100:5.1f} %  sync lost {n['lost_s']:5.2f} s  dots {n['dots']:5.0f}  "
                f"luma {n['luma']:5.1f}  no colour {n['no_colour'] * 100:3.0f} %  C/N {n['cn']:4.1f}  {n['pictures']} pictures{back}",
                flush=True,
            )


if __name__ == "__main__":
    main()
