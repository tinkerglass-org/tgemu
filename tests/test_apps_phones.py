# SPDX-License-Identifier: AGPL-3.0-or-later
"""Phones on the hotspot of TinkerGlass's own Network (goggles/phones.py): without a page none of them looks for one, and with the pinned
platform's page each of them opens it. A platform with Network in its core has no page of its own: there a mod can hold one (tg_captive.h),
and the test looks at the lease that a phone gets meanwhile.
"""

import json
import pathlib
import shutil
import sys
import tempfile
import time
from unittest import mock

from apps.network import CORE, Netroot, cleanup_links, create_bridge_hotspot, in_own_root, outside
from chain.paths import PLATFORM, ROOT
from goggles.phones import KINDS, look

PAGE = "http://192.168.4.1/gui"
KNOWN = ("iphone_back", "DNS has no netcts.cdn-apple.com (code 5)")  # the pinned platform's page refuses that name


def phone(helper, kind, *then):
    done = helper.cmd("/usr/bin/python3", ROOT / "goggles/phones.py", kind, *then, check=False, timeout=60)
    return json.loads(done.stdout) if done.returncode == 0 else {"error": done.stderr[-400:]}


def judged():
    """What a phone makes of a page. Another one can have the word Success in it, and is a sign-in page all the same."""
    wrong, lease = [], {"router": "192.168.4.1", "dns": "192.168.4.1"}
    for kind, status, text, finds in (
        ("iphone", 200, "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>", "internet"),
        ("iphone", 200, "<title>Hotel</title>Success! You are on our Wi-Fi.", "sign-in"),
        ("android", 204, "", "internet"),
        ("android", 200, "<title>Hotel</title>", "sign-in"),
    ):
        with mock.patch("goggles.phones.fetch", lambda *_, answer=(status, None, text): answer):
            if (got := look(kind, lease)["finds"]) != finds:
                wrong.append(f"{kind} makes {got} of {status} {text!r}")
    return wrong


def held(nr, helpers):
    """A process holds the page, then it ends: the lease of each phone names the goggles as gateway and DNS, then no more."""
    wrong, holder = [], helpers[1].proc
    start = pathlib.Path(f"/proc/{holder.pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    nr.run_file("captive").write_text(f"pid={holder.pid}\nstart={start}\n")
    nr.network("up")

    def expect(there, wanted):
        got = phone(helpers[0], "iphone").get("lease", {})
        print(f"held: {there}: {got}")
        if (got.get("router"), got.get("dns")) != (wanted, wanted):
            wrong.append(f"the page is held: {there}, and the lease is {got}")

    expect(True, "192.168.4.1")
    holder.kill()
    holder.wait()
    conf, end = nr.run_file("dnsmasq.conf"), time.monotonic() + 20  # Network looks once a second
    while "dhcp-option=3," in conf.read_text() and time.monotonic() < end:
        time.sleep(0.2)
    time.sleep(1)  # dnsmasq is started after it
    expect(False, "")
    nr.network("down")
    return wrong


def main():
    wrong, work = judged(), pathlib.Path(tempfile.mkdtemp(prefix="tgemu-phones-"))
    nr, helpers = Netroot(work / "root"), create_bridge_hotspot()
    try:
        for page in (0,) if CORE else (0, 1):
            nr.write_conf(f"mode=hotspot\nap_ssid=mine\nap_psk=a-long-pass-phrase\nchannel=6\nportal={page}\n")
            rc, _, said = nr.network("up")
            if rc:
                wrong.append(f"no hotspot: {said[-300:]}")
            for kind in KINDS:
                got = phone(helpers[0], kind, *(["http://192.168.4.1/release"] if page else []))
                print(json.dumps(got))
                if not got.get("lease", {}).get("address", "").startswith("192.168.4."):
                    wrong.append(f"{kind}: no address: {got}")
                elif not page and got["finds"] != "nothing":
                    wrong.append(f"{kind} looks for a page though there is none: {got}")
                elif page and (kind, got.get("why")) == KNOWN:
                    print(f"known: {kind} finds no page: {got['why']}")
                elif page and (got["finds"], got.get("page"), got.get("status")) != ("sign-in", PAGE, 200):
                    wrong.append(f"{kind} does not open the page: {got}")
                # let go, an iPhone calls this the internet, and the page does not come again; Android never does, and keeps its mobile data
                elif page and got["then"] != ("internet" if kind == "iphone" else "sign-in"):
                    wrong.append(f"{kind} after the page let it go: {got['then']}")
            nr.network("down")
        if (PLATFORM / "device/sdk/tg_captive.h").exists():
            wrong += held(nr, helpers)
    finally:
        nr.close()
        for helper in helpers:
            helper.stop()
        cleanup_links()
    shutil.rmtree(work, ignore_errors=True)
    for line in wrong:
        print("FAIL", line)
    print("all good" if not wrong else "FAILED")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(in_own_root(__file__) if outside() else main())
