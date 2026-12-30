# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast check of the real PC Display bridge and platform hub with mcu_fake: v4 panel client, poses, old client.

Skips if the apps are not built (`./tgemu setup apps`).
"""

import json
import pathlib
import shutil
import tempfile


def main():
    from apps.common import small_clip
    from apps.pcdisplay import PCBridge, client

    root = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-pcdisplay-"))
    clip = small_clip(root / "small.h264")
    br = PCBridge(root / "pcd").start()
    wrong = []
    try:
        c = client(
            br.port,
            "--mode=stream",
            f"--clip={clip}",
            "--fps=45",
            "--seconds=1.2",
            "--headtrack-at=0.2",
            "--headtrack-off-at=0.9",
            "--unplug",
            timeout=15,
        )
        if not c.get("ok") or c.get("exit") != 0:
            wrong.append(f"stream client failed: {c.get('errors')} {c.get('fatal')}")
        info = c.get("info") or {}
        if info.get("version") != 4 or (info.get("width"), info.get("height")) != (1920, 1080) or info.get("decoder") != 0:
            wrong.append(f"bad INFO: {info}")
        if (c.get("configure") or {}).get("status") != 0:
            wrong.append(f"Configure not READY: {c.get('configure')}")
        if c.get("frameReports", 0) < 30 or c.get("frameReports") != c.get("sentFrames"):
            wrong.append(f"frames sent/reported: {c.get('sentFrames')}/{c.get('frameReports')}")
        ht = c.get("headtrack") or {}
        if ht.get("poses", 0) < 60 or not (80 <= (ht.get("activeRateHz") or 0) <= 120):
            wrong.append(f"head tracking poses/rate: {ht.get('poses')} {ht.get('activeRateHz')}")
        if ht.get("sources") != [3]:
            wrong.append(f"pose source: {ht.get('sources')}")
        if br.mcu() != "off":
            wrong.append(f"MCU not stopped after unplug: {br.mcu()}")
        probe = client(br.port, "--mode=probe", timeout=6)
        if not probe.get("ok"):
            wrong.append(f"next PC could not connect: {probe.get('errors')}")
        old = client(br.port, "--mode=old", timeout=6)
        if not old.get("closedAfterOld") or "protocol error" not in br.log():
            wrong.append(f"old protocol was not rejected: {old.get('closedAfterOld')} {br.log()[-200:]}")
        probe2 = client(br.port, "--mode=probe", timeout=6)
        if not probe2.get("ok"):
            wrong.append("bridge did not serve the next PC after the old client")
        print(
            json.dumps(
                {
                    "frames": [c.get("sentFrames"), c.get("frameReports")],
                    "firstFrameMs": c.get("firstFrameMs"),
                    "delay": c.get("delay"),
                    "poses": ht.get("poses"),
                    "activeRateHz": ht.get("activeRateHz"),
                    "mcu": br.mcu(),
                    "old_closed": old.get("closedAfterOld"),
                    "probe": probe2.get("ok"),
                    "wrong": wrong,
                },
                indent=1,
            )
        )
    finally:
        br.stop()
        shutil.rmtree(root, ignore_errors=True)
    print("all good" if not wrong else "FAILED")
    return 0 if not wrong else 1


if __name__ == "__main__":
    raise SystemExit(main())
