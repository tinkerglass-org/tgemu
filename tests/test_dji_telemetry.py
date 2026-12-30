# SPDX-License-Identifier: AGPL-3.0-or-later
"""dji/feed.py decodes the flight's CRSF telemetry into the state dji/shim/telemetry.c reads: position, attitude, mode."""

import pathlib
import shutil
import struct
import subprocess
import tempfile
import threading
import time

import dji.feed as feed
from chain import crsf, paths

LAT, LON = 36.0198, -75.6687


class Sandbox:
    def __init__(self, tmp):
        self.tmp = pathlib.Path(tmp)


def make_feed(tmp):
    one = feed.Feed.__new__(feed.Feed)
    one.folder = pathlib.Path(tmp)
    one.sandbox = Sandbox(tmp)
    one.ended, one.flying, one.began, one.wrote, one.programs = threading.Event(), False, time.monotonic(), 0.0, []
    one.state = {
        "lat": 0.0,
        "lon": 0.0,
        "home_lat": LAT,
        "home_lon": LON,
        "yaw": 0.0,
        "alt": 0.0,
        "speed": 0.0,
        "course": 0.0,
        "home_alt": 0.0,
        "armed": 0,
        "home_valid": 0,
        "sats": 0,
    }
    return one


def main():
    position = crsf.frame(crsf.GPS, struct.pack(">iiHHHB", round((LAT + 0.0001) * 1e7), round((LON + 0.0001) * 1e7), 360, 12300, 1005, 12))
    attitude = crsf.frame(crsf.ATTITUDE, struct.pack(">hhh", 0, 0, round(1.5707963 * 1e4)))
    armed = crsf.frame(crsf.MODE, b"ANGLE")
    disarmed = crsf.frame(crsf.MODE, b"ANGLE*")
    with tempfile.TemporaryDirectory(prefix="tgemu-telem-") as name:
        one = make_feed(name)
        one.telemetry(position.hex())
        one.wrote = 0.0
        one.telemetry(attitude.hex())
        file = pathlib.Path(name) / "telemetry"
        state = feed.TELEMETRY.unpack(file.read_bytes())
        assert state[0] > LAT and state[1] > LON and state[2:4] == (LAT, LON), state
        assert (
            abs(state[4] - 90.0) < 0.1
            and state[5] == 5.0
            and abs(state[6] - 10.0) < 0.01
            and abs(state[7] - 123.0) < 0.01
            and state[8] == 5.0
        ), state
        assert state[9:] == (0, 1, 12), state
        one.wrote = 0.0
        one.telemetry(armed.hex())
        assert feed.TELEMETRY.unpack(file.read_bytes())[9] == 1
        one.wrote = 0.0
        one.telemetry(disarmed.hex())
        assert feed.TELEMETRY.unpack(file.read_bytes())[9] == 0
        few = crsf.frame(crsf.GPS, struct.pack(">iiHHHB", round(LAT * 1e7), round(LON * 1e7), 0, 0, 1000, 3))
        one.wrote = 0.0
        one.telemetry(few.hex())
        assert feed.TELEMETRY.unpack(file.read_bytes())[10:] == (1, 3), "home stays known with few satellites"
    if cc := shutil.which("cc"):
        with tempfile.TemporaryDirectory(prefix="tgemu-dji-payload-") as name:
            program = pathlib.Path(name) / "payload"
            subprocess.run(
                [cc, "-I", paths.ROOT / "dji/shim", "-o", program, paths.ROOT / "tests/dji_payload_test.c", "-lm", "-ldl", "-pthread"],
                check=True,
            )
            assert subprocess.run([program], check=True, capture_output=True).stdout.strip() == b"all good"
    print("all good")


if __name__ == "__main__":
    main()
