# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hotspot of TinkerGlass's own Network: the channel it takes by itself among made-up networks, and settings that hostapd refuses."""

import pathlib
import re
import shutil
import sys
import tempfile
import time

from apps.network import CORE, PLATFORM, Netroot, cleanup_links, in_own_root, outside, run
from goggles.air import AROUND, around
from setup.mods import folder

QUIET = {"none": 1, "neighbour": 11, "crowded": 11}  # 40 MHz on 3 reaches to 7 and disturbs up to 10; crowded has nothing above 7
CUT_SHORT = 6  # crowded, by a Network that takes 64 KB of the scan only, as the pinned platform's: it never hears of 3 to 7


def searches():
    """Does its source ask `iw` for a scan? TinkerGlass's main does not: it takes channel 1 where none is set."""
    sources = PLATFORM / "device/core/network" if CORE else folder(PLATFORM, "network")
    return any(re.search(r'TG_WIFI_IW\b[^;]*"scan"', file.read_text()) for file in sources.rglob("*.c"))


def hotspot(nr, *settings):
    nr.write_conf("".join(f"{line}\n" for line in ("mode=hotspot", "ap_ssid=mine", "ap_psk=a-long-pass-phrase", *settings)))
    began = time.monotonic()
    rc, _, said = nr.network("up")
    conf = nr.run_file("hostapd.conf")
    channel = re.search(r"^channel=(\d+)$", conf.read_text(), re.M) if conf.exists() else None
    left = nr.network("down")[0]
    return rc, channel and int(channel[1]), time.monotonic() - began, said, left


def scans(nr):
    """What `iw` finds without and with the hotspot, and what becomes of a device on it."""
    wrong = []
    (nr.root / "dev/networks").write_text(around(AROUND["neighbour"]))
    run(["ip", "link", "add", "near", "type", "veth", "peer", "name", "far"])
    run(["ip", "link", "set", "near", "master", "wlan0"])
    for up in (False, True):
        if up and nr.network("up")[0]:
            wrong.append("no hotspot to scan with")
        run(["ip", "link", "set", "wlan0", "up"])
        began = time.monotonic()
        rc, out, _ = nr.chroot(["/system/bin/iw", "dev", "wlan0", "scan", "freq", "2412", "2422"])
        took, found = time.monotonic() - began, out.count("BSS 02")
        there = "near" in run(["ip", "link", "show", "master", "wlan0"]).stdout
        said = f"a scan, hotspot {'on' if up else 'off'}: {took:.2f} s, {found} networks, a device {'stays' if there else 'is cut off'}"
        print(said)
        if rc or found != (0 if up else 1) or there == up or not 0.5 < took < 1.5:
            wrong.append(f"{said}, rc {rc}")
    nr.network("down")
    run(["ip", "link", "del", "near"])
    return wrong


# hostapd.conf, and whether our stand-in starts with it. The network program checks its settings itself and writes none of the bad ones.
CONFS = {
    "ssid=mine\nhw_mode=g\nchannel=6\nwpa=2\nwpa_passphrase=12345678": True,
    f"ssid={'n' * 32}\nhw_mode=g\nchannel=13": True,
    "ssid=mine\nhw_mode=a\nchannel=36\ncountry_code=DE": True,
    "ssid=\nhw_mode=g\nchannel=6": False,
    f"ssid={'n' * 33}\nhw_mode=g\nchannel=6": False,
    "ssid=mine\nhw_mode=g\nchannel=6\nwpa=2\nwpa_passphrase=1234567": False,
    f"ssid=mine\nhw_mode=g\nchannel=6\nwpa=2\nwpa_passphrase={'p' * 64}": False,
    "ssid=mine\nhw_mode=g\nchannel=0": False,
    "ssid=mine\nhw_mode=g\nchannel=14": False,
    "ssid=mine\nhw_mode=a\nchannel=36": False,
}


def refuses(nr):
    wrong = []
    for conf, starts in CONFS.items():
        (nr.root / "tmp/hostapd.conf").write_text(f"interface=wlan0\n{conf}\n")
        rc, _, said = nr.chroot(["/system/bin/hostapd", "-B", "/tmp/hostapd.conf"])
        if (rc == 0) != starts:
            wrong.append(f"hostapd: {rc} {said.strip()} for {conf!r}")
        nr.kill_all(("hostapd",))
    return wrong


def main():
    wrong, work = [], pathlib.Path(tempfile.mkdtemp(prefix="tgemu-hotspot-"))
    run(["ip", "link", "add", "wlan0", "type", "bridge"])
    nr = Netroot(work / "root")
    there = nr.root / "dev/networks"
    try:
        if not searches():
            print("known: this Network does not look for a quiet channel")
        for name, quiet in QUIET.items() if searches() else ():
            there.write_text(around(AROUND[name]))
            rc, channel, _, said, _ = hotspot(nr, "channel=0")
            print(f"{name}: channel {channel}: {said.strip()[:200]}")
            if name == "crowded" and not CORE and channel == CUT_SHORT:
                print("known: this Network takes the first 64 KB of a scan only")
                quiet = CUT_SHORT
            if rc or channel != quiet or "(scanned" not in said:
                wrong.append(f"{name}: channel {channel}, {quiet} is quiet: {said[-300:]}")
        there.write_text(around(AROUND["neighbour"], takes_ms=20000))
        rc, channel, took, said, _ = hotspot(nr, "channel=0")
        if searches() and (rc or channel != 1 or took > 12 or "the scan failed" not in said):
            wrong.append(f"a scan without an end: channel {channel} after {took:.0f} s: {said[-300:]}")
        rc, channel, _, said, _ = hotspot(nr, "channel=4")
        if rc or channel != 4:
            wrong.append(f"channel 4 asked for: {channel}: {said[-300:]}")
        wrong += scans(nr)
        wrong += refuses(nr)
        for name in ("hostapd", "dnsmasq"):  # one that does not start; with the second, hostapd runs by then
            program = nr.root / "system/bin" / name
            program.rename(f"{program}.ok")
            program.write_text("#!/bin/sh\necho no card >&2\nexit 1\n")
            program.chmod(0o755)
            rc, _, said = nr.network("up")
            left = nr.chroot_procs(), nr.state(), nr.run_file("hostapd.pid").exists()  # before a `down` can tidy up
            print(f"without {name}: {rc}, left {left}: {said.strip()[-120:]}")
            if not rc or any(left):
                wrong.append(f"{name} does not start: rc {rc}, left {left}: {said[-300:]}")
            if nr.network("down")[0]:
                wrong.append(f"down after a start without {name}")
            program.unlink()
            pathlib.Path(f"{program}.ok").rename(program)
    finally:
        nr.close()
        cleanup_links()
    shutil.rmtree(work, ignore_errors=True)
    for line in wrong:
        print("FAIL", line)
    print("all good" if not wrong else "FAILED")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(in_own_root(__file__) if outside() else main())
