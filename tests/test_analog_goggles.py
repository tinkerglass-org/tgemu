# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Analog mod in emulated goggles: on a recorded receive stream it replays the file through its service and viewer; on
the made-up air it tunes, searches and shows the Audience, and both report picture and performance through `./tgemu goggles analog`."""

import ctypes
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

from analog import iq, still
from chain.paths import BIN, BUILD, ROOT
from goggles.build import PLATFORM
from setup import mods

STEADY = "ground=0 scatter=90 power_mw=25 seed=3"


def run(*words):
    done = subprocess.run(
        [sys.executable, str(ROOT / "tgemu"), "goggles", "analog", *words],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-2500:] + done.stderr[-800:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def refresh_wait():
    """Without a panel there is no refresh: the wait for one has to take its 20 ms and say so. The viewer paces itself by it."""
    library = ctypes.CDLL(str(BUILD / "native/system/lib64/libduml_hal.so"))
    began = time.monotonic()
    assert library.duss_hal_display_wait_sync_signal(None) != 0
    assert time.monotonic() - began > 0.015


def main():
    refresh_wait()
    if not iq.BENCH.exists():
        sys.exit("not built: ./tgemu setup analog")
    with tempfile.TemporaryDirectory(prefix="tgemu-analog-goggles-") as name:
        folder = pathlib.Path(name)
        still.fields(still.card()).tofile(folder / "ntsc")
        made = folder / "made"
        made.mkdir()
        capture = made / "made.iqp"
        # upstream's viewer replays one-byte phase frames only, one antenna's, and it has no Audience; the fork's takes all four
        fork = (mods.folder(PLATFORM, "analog") / "view/audience.c").exists()
        (folder / "conf").write_text("" if fork else "antennas=Best one\n")
        argv = [
            str(BIN / "analog/analog_bench"),
            "-v",
            folder / "ntsc",
            "-a",
            STEADY,
            "-t",
            "0.6",
            "-w",
            str(capture),
            "-o",
            str(made),
            "-c",
            str(folder / "conf"),
        ]
        subprocess.run(argv, check=True, stderr=subprocess.DEVNULL, env={"AIR_ALONE": "1", "OMP_NUM_THREADS": "1"})
        report = run(str(capture), "--seconds", "1", "--json")
        assert report["status"].get("state") == "viewing", report
        assert report["status"].get("video") == "1" and report["status"].get("sync") == "100", report["status"]
        assert report["status"].get("channel") == "R1", report["status"]
        assert not report["faults"], report
        analog = report["performance"]["parts"].get("analog")
        assert analog and analog["processes"] >= 2 and analog["cpu_s"] > 0, report["performance"]
        assert report["performance"]["updates_per_s"] > 1, report["performance"]

        report = run("--air", "--search", *["--audience"] * fork, "--seconds", "1", "--json")
        assert report["capture"] is None, report
        if len(os.sched_getaffinity(0)) >= 8:  # the air takes about four of them
            assert report["performance"]["updates_per_s"] > 30, "the air falls behind real time"
        assert report["status"].get("state") == "viewing", report
        assert report["status"].get("video") == "1" and report["status"].get("sync") == "100", report["status"]
        assert report["status"].get("channel") == "R1", report["status"]
        assert not report["faults"], report
        assert any("search: found R1 5658 MHz" in line for line in report["ok"]), report["ok"]
        assert not fork or any("audience: 0 R 1 5658 live ntsc" in line for line in report["ok"]), report["ok"]
        analog = report["performance"]["parts"].get("analog")
        assert analog and analog["processes"] >= 2 and analog["cpu_s"] > 0, report["performance"]
    print("all good")


if __name__ == "__main__":
    main()
