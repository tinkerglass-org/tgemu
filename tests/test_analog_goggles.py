# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Analog mod in emulated goggles on a recorded receive stream: the stock menu's ANALOG row, its channel list, its
service and own viewer replaying the file, and the picture and performance reported by `./tgemu goggles analog`."""

import json
import pathlib
import subprocess
import sys
import tempfile

from analog import iq, still
from chain.paths import BIN, ROOT

STEADY = "ground=0 scatter=90 power_mw=25 seed=3"


def main():
    if not iq.BENCH.exists():
        sys.exit("not built: ./tgemu setup analog")
    with tempfile.TemporaryDirectory(prefix="tgemu-analog-goggles-") as name:
        folder = pathlib.Path(name)
        still.fields(still.card()).tofile(folder / "ntsc")
        made = folder / "made"
        made.mkdir()
        capture = made / "made.iqp"
        argv = [str(BIN / "analog/analog_bench"), "-v", folder / "ntsc", "-a", STEADY, "-t", "0.6", "-w", str(capture), "-o", str(made)]
        subprocess.run(argv, check=True, stderr=subprocess.DEVNULL, env={"AIR_ALONE": "1", "OMP_NUM_THREADS": "1"})
        done = subprocess.run(
            [sys.executable, str(ROOT / "tgemu"), "goggles", "analog", str(capture), "--seconds", "1", "--json"],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-800:]
        report = json.loads(done.stdout.strip().splitlines()[-1])
        assert report["status"].get("state") == "viewing", report
        assert report["status"].get("video") == "1" and report["status"].get("sync") == "100", report["status"]
        assert report["status"].get("channel") == "R1", report["status"]
        assert not report["faults"], report
        analog = report["performance"]["parts"].get("analog")
        assert analog and analog["processes"] >= 2 and analog["cpu_s"] > 0, report["performance"]
        assert report["performance"]["updates_per_s"] > 1, report["performance"]
    print("all good")


if __name__ == "__main__":
    main()
