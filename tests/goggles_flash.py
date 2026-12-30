# SPDX-License-Identifier: AGPL-3.0-or-later
"""Does the flash (flash.c) forget what ext4 would, and only that? And do the power cuts notice a platform that never syncs?
python -m tests.goggles_flash [careless]     the second needs bundle-careless.zip: ./tgemu goggles build careless
"""

import concurrent.futures
import sys
import time

from goggles import checks
from goggles.build import CARELESS
from goggles.machine import Machine

DIR = "/data/local/tmp"
MANY = f"mkdir {DIR}/new; for i in $(seq 40); do head -c 9000 /dev/urandom > {DIR}/new/$i{{sync}}; done; mv {DIR}/new {DIR}/now"


def sizes(m):
    return [file.stat().st_size for file in m.path(f"{DIR}/now").iterdir()] if m.path(f"{DIR}/now").exists() else []


def after(m, line, wait=0.0, orderly=False):
    m.boot()
    m.sh(line, check=True)
    time.sleep(wait)
    if orderly:
        m.ask(prop=["sys.powerctl", "off"])
        m.goes_down()
    else:
        m.cut()


def main():
    with Machine(name="flash", seed=5) as m:
        after(m, MANY.format(sync="; sync"))
        assert sizes(m) == [], "a rename that nothing synced came through a cut at once"
        after(m, f"rm -rf {DIR}/*; sync")
        after(m, MANY.format(sync=""), wait=5.5)
        got = sizes(m)
        assert len(got) == 40 and 0 in got, f"files that nobody synced are whole after a cut: {got}"
        after(m, f"rm -rf {DIR}/*; sync; " + MANY.format(sync="") + "; sync")
        assert sizes(m) == [9000] * 40, f"synced files are not whole: {sizes(m)}"
        after(m, f"cd {DIR}; rm -rf now; echo old > a; sync; echo new > b; mv b a; echo 1 > c; sync; echo 2 >> c", wait=5.5)
        assert m.read(f"{DIR}/a") == "new\n", "a file that replaced another one is not whole (auto_da_alloc)"
        assert m.read(f"{DIR}/c") in ("1\n2\n", "1\n\0\0"), f"an append: {m.read(f'{DIR}/c')!r}"
        after(m, f"echo last > {DIR}/d", orderly=True)
        assert m.read(f"{DIR}/d") == "last\n", "lost at an orderly end"
        m.boot()
        m.sh(f"sync; cd {DIR}; touch e; sync")
        m.cut_at(6)  # n1: made, its time set, three file systems synced; then n2
        m.sh("for i in 1 2 3 4 5 6; do touch /data/local/tmp/n$i; sync; done")
        assert m.goes_down(5) == -9, "the cut did not come at the change that was asked for"
        assert not m.path(f"{DIR}/n2").exists() and m.path(f"{DIR}/n1").exists(), "cut at another change"
    print("the flash forgets what nobody synced, and nothing else: ok")
    if "careless" not in sys.argv:
        return 0
    if not CARELESS.exists():
        sys.exit("not built: ./tgemu goggles build careless")
    top = checks.new_folder("careless")
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda seed: checks.run(f"cut.careless@{seed}", top), range(1, 7)))
    lost = [fault for result in results for fault in result["faults"] if "was saved" in fault or "damaged" in fault]
    assert lost, f"a platform that never syncs came through: {results}"
    print(f"a platform that never syncs is noticed: {lost[0]}")
    return 0


sys.exit(main())
