# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast check of the real Screen Cast bridge over its fake liveview clip: wire viewer, HTTP API, QUIT.

Skips if the apps are not built (`./tgemu setup apps`).
"""

import json
import pathlib
import shutil
import tempfile
import time
import urllib.request

SKIPPED = 77  # tests/all.py


def main():
    from apps.common import ASSET, PIXFMT_H264, VERSION, Bridge, WireViewer, small_clip

    if not ASSET.exists():
        print("this platform has no Screen Cast in its tree; `./tgemu goggles check network_moves` runs the released one")
        return SKIPPED
    root = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-screencast-"))
    clip = small_clip(root / "small.h264")
    b = Bridge(root, clip1=clip, clip2=clip, period_us=22222).start()
    wrong = []
    try:
        viewer = WireViewer(b, nonce=42).start()
        if not viewer.wait_first(5):
            wrong.append("no first frame from the bridge")
        time.sleep(1.25)
        snap = viewer.snapshot()
        if snap["info"] is None or snap["info"]["version"] != VERSION or snap["info"]["pixfmt"] != PIXFMT_H264:
            wrong.append(f"bad INFO: {snap['info']}")
        elif (snap["info"]["w"], snap["info"]["h"]) != (1920, 1080):
            wrong.append(f"bad INFO size: {snap['info']}")
        if snap["frames"] < 10 or snap["lost"] != 0:
            wrong.append(f"frames/lost: {snap['frames']}/{snap['lost']}")
        if not snap["stat"]:
            wrong.append("no STAT from the bridge")
        with urllib.request.urlopen(f"http://{b.addr}:{b.http}/", timeout=3) as r:
            page = r.read()
            if r.status != 200 or b'id="video"' not in page:
                wrong.append(f"viewer page status {r.status}, {len(page)} bytes")
        cast = json.loads(urllib.request.urlopen(f"http://{b.addr}:{b.http}/api/cast", timeout=3).read())
        if cast.get("app") != "screencast" or cast.get("state") != "live" or cast.get("viewers") != 1:
            wrong.append(f"/api/cast: {cast}")
        viewer.stop(quit_first=True)
        end = time.monotonic() + 2
        while time.monotonic() < end and "1 watching" in b.status():
            time.sleep(0.05)
        if "1 watching" in b.status():
            wrong.append("viewer count did not drop after QUIT/close")
        print(
            json.dumps(
                {
                    "frames": snap["frames"],
                    "lost": snap["lost"],
                    "stat": snap["stat"],
                    "first_frame_ms": round(snap["first_frame_ms"], 1) if snap["first_frame_ms"] is not None else None,
                    "info": snap["info"],
                    "cast": {k: cast.get(k) for k in ("app", "version", "wire", "state", "viewers", "w", "h", "fps")},
                    "wrong": wrong,
                },
                indent=1,
            )
        )
    finally:
        b.stop()
        shutil.rmtree(root, ignore_errors=True)
    print("all good" if not wrong else "FAILED")
    return 0 if not wrong else 1


if __name__ == "__main__":
    raise SystemExit(main())
