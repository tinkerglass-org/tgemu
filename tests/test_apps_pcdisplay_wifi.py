# SPDX-License-Identifier: AGPL-3.0-or-later
"""PC Display's own bridge behind the made-up Wi-Fi: what a stall does to pictures and poses, and what a limit on their number is worth.

The bridge has its null decoder here: it says "shown" as soon as it has a picture. Skips if the apps are not built (`./tgemu setup apps`).
"""

import pathlib
import shutil
import tempfile

from apps.clips import clip, stripped, units
from apps.pcdisplay import PCBridge, Trace, client
from apps.wifi_link import Link
from chain.alone import isolate

STALL_MS = 600


def main():
    root = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-pcdisplay-wifi-"))
    wrong = []

    def check(name, good, detail=""):
        print(f"{'ok  ' if good else 'FAIL'} {name}{': ' + str(detail) if detail != '' else ''}", flush=True)
        if not good:
            wrong.append(name)

    bridge = PCBridge(root / "pcd").start()

    def stream(film, *words, seconds=5, direct=False, **air):
        link = None if direct else Link(bridge.port, **air)
        file = root / "trace.json"
        said = client(
            link.port if link else bridge.port,
            f"--clip={film}",
            "--fps=100",
            f"--seconds={seconds}",
            "--headtrack-at=0.1",
            f"--trace={file}",
            "--unplug",
            *words,
            timeout=seconds + 20,
        )
        if link:
            link.close()
        if not said.get("ok") or said.get("exit"):
            raise SystemExit(f"FAIL the client: {said} {bridge.log()[-500:]}")
        trace = Trace(file)
        return said, trace, trace.summary()

    try:
        busy = clip(root / "busy.h264")
        _, _, direct = stream(busy, direct=True, seconds=3)
        check("a cable: no picture lost, none old", not direct["never_shown"] and not direct["old"], direct)

        said, _, calm = stream(busy, "--limit=5", stalls="calm")
        check(
            "calm air: nothing lost, and the limit of 5 leaves next to nothing out", not calm["never_shown"] and said["leftOut"] <= 5, calm
        )
        check("calm air: 1 to 5 ms more than the cable", 1 < calm["age_ms"][0] - direct["age_ms"][0] < 5)

        hold = {"once": [(2.0, STALL_MS)]}
        _, _, free = stream(busy, **hold)
        check("a stall, no limit: all of the pictures come late, one behind the other", free["old"] > 45 and not free["never_shown"], free)
        said, _, held = stream(busy, "--limit=5", **hold)
        check(
            "a stall, at most 5 on their way: 5 old ones, and 2 sent to see whether reports got lost",
            held["old"] <= 7 and not held["never_shown"],
            held,
        )
        check("the PC left out what was taken meanwhile", 35 < said["leftOut"] < 65, said["leftOut"])
        for name, one in (("pictures", held["longest_without_picture_ms"]), ("poses", held["longest_without_pose_ms"])):
            check(f"the stall is one gap in the {name}", STALL_MS - 20 < one < STALL_MS + 60, one)

        # a still screen from an encoder with a constant bitrate
        padded = clip(root / "padded.h264", moving=False, padded=True)
        data = padded.read_bytes()
        filler = sum(end - start for kind, start, end in units(data) if kind == 12) / len(data)
        bare = stripped(padded, root / "bare.h264")
        first, _, one = stream(padded, seconds=2, stalls="calm")
        second, _, two = stream(bare, seconds=2, stalls="calm")
        check("filler: a padded still screen is mostly that", filler > 0.8, f"{filler:.0%}")
        check("filler: it changes nothing in what is shown", not one["never_shown"] and not two["never_shown"])
        check("filler: without it the still screen takes a fifth of the air or less", second["sentBytes"] * 5 < first["sentBytes"])

        four = clip(root / "four.h264", count=50, slices=4)
        slices = sum(kind in (1, 5) for kind, _, _ in units(four.read_bytes()))
        said, _, _ = stream(four, seconds=1)
        average = four.stat().st_size / 50
        got = said["sentBytes"] / said["sentFrames"]
        check(
            "four slices a picture go out as one picture",
            slices == 200 and 0.8 < got / average < 1.2,
            f"{slices} slices, {got:.0f} bytes each",
        )
    finally:
        bridge.stop()
        shutil.rmtree(root, ignore_errors=True)
    print("all good" if not wrong else "FAILED")
    return 1 if wrong else 0


if __name__ == "__main__":
    isolate()  # some computers have a program that calls every new port: the link would take it for a PC
    raise SystemExit(main())
