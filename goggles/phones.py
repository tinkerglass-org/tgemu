# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a phone does when it has joined a Wi-Fi: it takes an address, asks for a name that it knows, fetches a page whose answer it knows,
and offers a sign-in page if another one comes. Run in the phone's own network: python3 phones.py KIND. Prints what it found as JSON.

"iphone_back" is a recording of iOS 27 that came back to a hotspot which it knew. "iphone" is its first visit, not recorded: what it asks
and the page that it expects are public, its agent begins as TinkerGlass's portal expects it, and the number in it is made up.
"android" is recorded: an Android 17 at its first visit, whose build asks another host for the same page. Standard library only: it runs
on the system's Python.
"""

import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import urllib.parse

# the agent of Android's own probe
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/60.0.3112.32 Safari/537.36"
PROXY = "Transparent%20network%20proxy%20for%20Apple%20system%20services CFNetwork Darwin"
APPLE = (1, 121, 3, 6, 15, 108, 114, 119, 162, 252)  # what it asks DHCP for
SUCCESS = "<title>success</title>"  # of Apple's page, in small letters
KINDS = {  # the DHCP options; which pages, in turn: URL, agent; what says that this is the internet
    "iphone": (APPLE, [("http://captive.apple.com/hotspot-detect.html", "CaptiveNetworkSupport-1 wispr")], SUCCESS),
    "iphone_back": (APPLE, [("http://netcts.cdn-apple.com/", PROXY)], SUCCESS),
    "android": (
        (1, 3, 6, 15, 26, 28, 51, 58, 59, 43, 114, 108),
        [("http://connectivitycheck.gstatic.com/generate_204", CHROME), ("http://www.google.com/gen_204", CHROME)],
        204,
    ),
}
LEASE = """#!/bin/sh
case "$1" in bound|renew)
  ip addr flush dev $interface; ip addr add $ip/$mask dev $interface
  [ -n "$router" ] && ip route replace default via $router dev $interface
  echo "$ip|$router|$dns|$lease" > "$0.got" ;;
esac
"""


def lease(options):
    with tempfile.TemporaryDirectory() as folder:
        script = pathlib.Path(folder) / "lease"
        script.write_text(LEASE)
        script.chmod(0o755)
        asked = [word for n in options for word in ("-O", str(n))]
        argv = ["busybox", "udhcpc", "-i", "eth0", "-n", "-q", "-o", "-t", "8", "-T", "1", *asked, "-s", script]
        subprocess.run(argv, capture_output=True, check=False)
        got = pathlib.Path(f"{script}.got")
        return dict(zip(("address", "router", "dns", "seconds"), got.read_text().strip().split("|"), strict=True)) if got.exists() else {}


def resolve(server, name):
    """(its address, or None; why not). Asked for together with type 65 (HTTPS), as an iPhone does."""
    words = b"".join(bytes((len(part),)) + part.encode() for part in name.split(".")) + b"\0"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(2)
        for kind in (65, 1):
            s.sendto(bytes((0, kind, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0)) + words + bytes((0, kind, 0, 1)), (server, 53))
        try:
            for _ in range(2):
                said = s.recv(1500)
                if said[1] == 1:
                    good = said[3] & 15 == 0 and said[7]
                    return (socket.inet_ntoa(said[-4:]), "") if good else (None, f"DNS has no {name} (code {said[3] & 15})")
        except OSError:
            pass
    return None, f"DNS does not answer for {name}"


def fetch(url, agent, dns):
    """(status, where it leads, the text)"""
    there = urllib.parse.urlsplit(url)
    host = there.hostname or ""
    address, why = (host, "") if re.fullmatch(r"[\d.]+", host) else resolve(dns, host)
    if not address:
        return None, None, why
    try:
        with socket.create_connection((address, there.port or 80), 5) as s:
            ask = f"GET {there.path or '/'} HTTP/1.1\r\nHost: {host}\r\nCache-Control: no-cache\r\nAccept: */*\r\nUser-Agent: {agent}\r\n"
            s.sendall(f"{ask}Connection: close\r\n\r\n".encode())
            said = b"".join(iter(lambda: s.recv(1 << 16), b"")).decode(errors="replace")
    except OSError as error:
        return None, None, str(error)
    head, _, body = said.partition("\r\n\r\n")
    leads = re.search(r"^location: (.*?)\r?$", head, re.I | re.M)
    return int(head.split()[1]), leads and urllib.parse.urljoin(url, leads[1]), body


def look(kind, got):
    """What the phone makes of the network: "internet", "sign-in" and the page that it opens, or "nothing"."""
    _, pages, good = KINDS[kind]
    if not got.get("router") or not got.get("dns"):
        return {"finds": "nothing", "why": "no gateway or no DNS: it does not ask"}
    asked, text = [], ""
    for url, agent in pages:
        status, leads, text = fetch(url, agent, got["dns"])
        asked.append([url, status, leads])
        if status is None:
            continue
        if status == good or (isinstance(good, str) and status == 200 and good in text.lower()):
            return {"finds": "internet", "asked": asked}
        for _ in range(5):
            if not leads:
                break
            url = leads
            status, leads, text = fetch(url, agent, got["dns"])
            asked.append([url, status, leads])
        title = re.search(r"<title>(.*?)</title>", text or "", re.S)
        return {"finds": "sign-in", "page": url, "status": status, "title": title and title[1].strip(), "asked": asked}
    return {"finds": "nothing", "why": text, "asked": asked}


def main():
    kind = sys.argv[1]
    got = lease(KINDS[kind][0])
    said = {"kind": kind, "lease": got, **look(kind, got)}
    for url in sys.argv[2:]:  # what the page that it opened fetches; then the phone looks once more
        fetch(url, CHROME, got.get("dns"))
        said["then"] = look(kind, got)["finds"]
    print(json.dumps(said))


if __name__ == "__main__":
    os.environ["PATH"] += ":/usr/sbin:/sbin"
    main()
