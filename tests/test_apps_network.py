# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast check of the real Network in its chroot: hotspot DHCP, join DHCP, clean down; and of the mod that it was, its portal and clock.

Re-executes itself under `unshare -Urmpnf --mount-proc` (the chroot needs a pid namespace for /proc).
Skips if the apps are not built (`./tgemu setup apps`).
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

from chain.paths import ROOT


def inner():
    from apps.network import (
        BIN_FOLDERS,
        CORE,
        Netroot,
        cleanup_links,
        create_bridge_hotspot,
        curl,
        dhcp_client,
        join_topology,
        lookup,
        portal_headers,
        stop_bg,
    )

    work = pathlib.Path(tempfile.mkdtemp(prefix="tgemu-network-"))
    wrong = []
    res = {}
    nr = Netroot(str(work / "net-hotspot"))
    helpers = []
    try:
        helpers = create_bridge_hotspot()
        nr.write_conf("mode=hotspot\nap_ssid=tggtest\nap_psk=correct-horse-battery\nchannel=6\nportal=1\n")
        rc, _out, err = nr.network("up")
        state = nr.state()
        res["hotspot_up"] = {"rc": rc, "address": state.get("address"), "mode": state.get("mode")}
        if rc != 0 or state.get("address") != "192.168.4.1" or state.get("mode") != "hotspot":
            wrong.append(f"hotspot up failed: rc {rc} state {state} err {err[-200:]}")
        h = helpers[0]
        dhcp = dhcp_client(h, nr.root / "client-dhcp.sh")
        ip = None
        for line in h.cmd("ip", "-4", "-o", "addr", "show", "dev", "eth0").stdout.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[2] == "inet":
                ip = parts[3].split("/")[0]
        res["dhcp"] = {"rc": dhcp["rc"], "ip": ip}
        if dhcp["rc"] != 0 or not ip or not ip.startswith("192.168.4."):
            wrong.append(f"DHCP failed: {dhcp['rc']} {ip}")
        if not CORE:
            a = lookup(h, "192.168.4.1", "captive.apple.com")
            if a["out"] != "192.168.4.1":
                wrong.append(f"portal DNS A: {a}")
            root = curl(h, "http://192.168.4.1/", extra=("-o", "/dev/null", "-w", "%{http_code} %{redirect_url}"))
            if root["out"] != "302 http://192.168.4.1/gui":
                wrong.append(f"portal root: {root}")
            gui = curl(h, "http://192.168.4.1/gui", extra=("-o", "/dev/null", "-w", "%{http_code} %{size_download}"))
            if not gui["out"].startswith("200 "):
                wrong.append(f"portal gui: {gui}")
            probe = portal_headers(h, "http://192.168.4.1/hotspot-detect.html", host="captive.apple.com")
            rel = portal_headers(h, "http://192.168.4.1/release")
            probe_after = portal_headers(h, "http://192.168.4.1/hotspot-detect.html", host="captive.apple.com")
            if probe["status"] != 302 or rel["status"] not in (200, 204) or probe_after["status"] != 200:
                wrong.append(f"captive flow before/release/after: {probe['status']}/{rel['status']}/{probe_after['status']}")
        for folder in BIN_FOLDERS[1:]:  # where mods from before start it
            rc, said, err = nr.network("status", folder=folder)
            if rc != 0 or "state=up" not in said or "address=192.168.4.1" not in said:
                wrong.append(f"status by {folder}: rc {rc} {said[-200:]} {err[-200:]}")
        down = nr.network("down")
        res["hotspot_down"] = {"rc": down[0], "left": nr.chroot_procs(), "state_exists": (nr.run_file("network.state")).exists()}
        if down[0] != 0 or res["hotspot_down"]["left"] or res["hotspot_down"]["state_exists"]:
            wrong.append(f"hotspot down not clean: {res['hotspot_down']}")
    finally:
        nr.close()
        for h in helpers:
            h.stop()
        cleanup_links()
    nr2 = None
    router = ntp = dhcpd = None
    try:
        nr2 = Netroot(str(work / "net-join"))
        router, ntp, dhcpd = join_topology(nr2, work, lease=10, with_ntp=True)
        nr2.write_conf("mode=join\nssid=home\npsk=test-passphrase\nband=24\nportal=1\n")
        rc, _out, err = nr2.network("up")
        state = nr2.state()
        res["join_up"] = {"rc": rc, "address": state.get("address"), "mode": state.get("mode")}
        if rc != 0 or state.get("address") != "192.168.77.50" or state.get("mode") != "join":
            wrong.append(f"join up failed: rc {rc} state {state} err {err[-200:]}")
        lease = nr2.run_file("dhcp.lease").read_text().strip() if nr2.run_file("dhcp.lease").exists() else ""
        if " 192.168.77.50 10 " not in lease:
            wrong.append(f"join lease: {lease!r}")
        if not CORE:
            clock_before = (nr2.root / "clock").read_text().strip()
            nrc, _nout, nerr = nr2.network("ntp", extra_env={"TG_LAUNCHED_BY": "test"})
            clock_after = (nr2.root / "clock").read_text().strip() if (nr2.root / "clock").exists() else ""
            routes = nr2.chroot(["/usr/sbin/ip", "route", "show"])[1]
            res["ntp"] = {"rc": nrc, "clock_before": clock_before, "clock_after": clock_after, "routes": routes.strip()}
            if nrc != 0 or "clock set from the internet" not in nerr or clock_after == clock_before or "162.159.200.123" in routes:
                wrong.append(f"join ntp: {res['ntp']} err {nerr[-200:]}")
            services = curl(router, f"http://{state.get('address')}/api/services")
            if services["rc"] != 0 or '"mode":"join"' not in services["out"]:
                wrong.append(f"join portal services: {services}")
        down = nr2.network("down")
        res["join_down"] = {"rc": down[0], "left": nr2.chroot_procs(), "state_exists": nr2.run_file("network.state").exists()}
        if down[0] != 0 or res["join_down"]["left"] or res["join_down"]["state_exists"]:
            wrong.append(f"join down not clean: {res['join_down']}")
    finally:
        stop_bg(ntp)
        stop_bg(dhcpd)
        if router:
            router.stop()
        if nr2:
            nr2.close()
        cleanup_links()
    shutil.rmtree(work, ignore_errors=True)
    print(json.dumps({**res, "wrong": wrong}, indent=1))
    print("all good" if not wrong else "FAILED")
    return 0 if not wrong else 1


def main():

    if os.environ.get("APPS_NETWORK_INNER") != "1":
        env = {**os.environ, "APPS_NETWORK_INNER": "1", "PYTHONPATH": str(ROOT)}
        r = subprocess.run(
            [
                "unshare",
                "-Urmpnf",
                "--mount-proc",
                "sh",
                "-c",
                f"ip link set lo up; exec {sys.executable} {pathlib.Path(__file__).resolve()}",
            ],
            env=env,
            check=False,
        )
        return r.returncode
    return inner()


if __name__ == "__main__":
    raise SystemExit(main())
