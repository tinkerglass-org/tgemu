# SPDX-License-Identifier: AGPL-3.0-or-later
"""A recorded receive stream (.iqp) made by the made-up air, read back and decoded by the Analog mod's own decoder: the file's
frames and samples, the picture, and the decode rate and CPU time with a budget that passes and one that fails."""

import json
import pathlib
import struct
import subprocess
import sys
import tempfile
import time

from analog import iq, still
from chain.paths import BIN, BUILD

STEADY = "ground=0 scatter=90 power_mw=25 seed=3"
# analog/native/live.c reads the camera's two shared files; empty ones are enough for the capture replay path.
VIDEO = 24 + 24 * 262208
RAW = 8 + 6 * (16 + 576 * 768 * 3)


def live_capture(folder, capture):
    """Runs analog_live with a capture instead of the air and returns its status once it shows a picture."""
    run = folder / "live"
    run.mkdir()
    (run / "video").write_bytes(struct.pack("<IIqII", 0x4F454456, 1, 0, 0, 0).ljust(VIDEO, b"\0"))
    (run / "raw").write_bytes(struct.pack("<II", 0, 1).ljust(RAW, b"\0"))
    (run / "air").write_text(f"capture={capture}\nchannel=5695\n")
    process = subprocess.Popen([str(BIN / "analog/analog_live"), str(run)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        status = run / "analog/analog.status"
        end = time.monotonic() + 8
        while time.monotonic() < end and not status.exists():
            time.sleep(0.1)
        return status.read_text() if status.exists() else ""
    finally:
        process.terminate()
        try:
            process.wait(3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main():
    if not iq.BENCH.exists():
        sys.exit("not built: ./tgemu setup analog")
    with tempfile.TemporaryDirectory(prefix="tgemu-iq-") as name:
        folder = pathlib.Path(name)
        still.fields(still.card()).tofile(folder / "ntsc")
        made = folder / "made"
        made.mkdir()
        capture = made / "made.iqp"
        argv = [str(BIN / "analog/analog_bench"), "-v", folder / "ntsc", "-a", STEADY, "-t", "1.3", "-w", str(capture), "-o", str(made)]
        subprocess.run(argv, check=True, stderr=subprocess.DEVNULL, env={"AIR_ALONE": "1", "OMP_NUM_THREADS": "1"})
        info = iq.inspect(capture)
        assert info["frames"] > 100 and info["samples"] > 1_000_000 and info["seconds"] > 1.2, info
        assert info["formats"] and info["continuous"], info
        result = iq.replay(capture, conf=["weak_recovery=1"])
        assert abs(result["air_s"] - info["seconds"]) < 0.01, "the whole capture is decoded"
        assert result["decoded"] and result["rows_bytes"] > 0, result
        assert result["realtime"] > 0.2 and result["cpu_percent"] > 0, result
        good = folder / "good.json"
        good.write_text(json.dumps({"realtime_min": 0.01, "cpu_max": 1000}))
        bad = folder / "bad.json"
        bad.write_text(json.dumps({"realtime_min": 9999}))
        for budget, want in ((good, 0), (bad, 1)):
            done = subprocess.run(
                [sys.executable, "-m", "analog.iq", "replay", str(capture), "--budget", str(budget)], capture_output=True, text=True
            )
            assert done.returncode == want, done.stdout + done.stderr
            if want:
                assert "over budget" in done.stderr, done.stderr
        capture.write_bytes(capture.read_bytes()[:-5])
        done = subprocess.run([sys.executable, "-m", "analog.iq", "inspect", str(capture)], capture_output=True, text=True)
        assert done.returncode == 1 and "incomplete payload" in done.stderr and "Traceback" not in done.stderr, done.stderr
        if not (BUILD / "sources/analog/view/audience.c").exists():
            # upstream's viewer replays one-byte phase frames only, one antenna's; the fork's takes all four
            (folder / "one.conf").write_text("antennas=Best one\n")
            subprocess.run(
                [*argv, "-c", folder / "one.conf"], check=True, stderr=subprocess.DEVNULL, env={"AIR_ALONE": "1", "OMP_NUM_THREADS": "1"}
            )
            assert list(iq.inspect(capture)["formats"]) == ["PHASE8"], iq.inspect(capture)
        status = live_capture(folder, capture)
        assert "state=viewing" in status and "sync=100" in status, status[:400]
    print("all good")


if __name__ == "__main__":
    main()
