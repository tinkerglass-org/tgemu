# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu replay: Betaflight flies again what a blackbox log has of a real flight.

The log needs GPS, a compass and a barometer, and Betaflight's blackbox fields for the attitude, the unfiltered gyro, the accelerometer and
the magnetometer switched on. Its flight then has a run of its own: ./tgemu run replay --set log=NAME
"""

import argparse
import pathlib

from replay import example, log, pack, truth


def main(words=None):
    options = argparse.ArgumentParser(prog="tgemu replay", description=__doc__)
    todo = options.add_subparsers(dest="todo", required=True, metavar="COMMAND")
    c = todo.add_parser("add", help="prepare a log: then ./tgemu run replay --set log=NAME")
    c.add_argument("file", type=pathlib.Path, help="the .bbl file")
    c.add_argument("--index", type=int, default=1, help="which log in the file, from 1 on")
    c.add_argument("--name", help="what to call it (default: the file's name)")
    c.add_argument("--declination", type=float, default=0.0, help="degrees: mag_declination of the drone")
    c.add_argument("--gps-delay", type=float, default=0.05, help="s from the receiver's measurement to its quickest arrival")
    todo.add_parser("example", help="a made-up flight in the place of a log, named example")
    todo.add_parser("list", help="the flights that are there")
    chosen = options.parse_args(words)
    if chosen.todo == "add":
        name = chosen.name or chosen.file.stem
        f = log.read(chosen.file, chosen.index)
        pack.pack(name, f, truth.smooth(f, chosen.gps_delay), chosen.declination)
        print(f"now: ./tgemu run replay --set log={name}")
    elif chosen.todo == "example":
        f, _ = example.made_up()
        pack.pack("example", f, truth.smooth(f, 0.05))
    else:
        for file in sorted(pack.PACKED.glob("*.npz")):
            print(file.stem)
    return 0
