#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small DHCP server for the joined-network tests. dnsmasq clamps a lease to 120 s, too long for
the Network mod's half-lease renewal and lease-expiry path; this answers DISCOVER/REQUEST with a
chosen lease time (default 10 s) on 192.168.77.0/24, gateway 192.168.77.1. The UDP client side is the
mod's real udhcpc, and the hotspot tests use dnsmasq. Run inside the router netns:
    python3 apps/dhcp_server.py [LEASE_SECONDS] [IFACE_ADDRESS]
"""

import socket
import struct
import sys
import time

LEASE = int(sys.argv[1]) if len(sys.argv) > 1 else 10
SERVER = "192.168.77.1"
MASK = "255.255.255.0"
POOL_FIRST, POOL_LAST = 50, 150
MAGIC = b"\x63\x82\x53\x63"


def ip_bytes(s):
    return socket.inet_aton(s)


def parse(data):
    if len(data) < 240 or data[236:240] != MAGIC:
        return None
    op, _htype, hlen, _hops = data[0], data[1], data[2], data[3]
    if op != 1 or hlen < 1 or hlen > 16:
        return None
    xid = data[4:8]
    flags = struct.unpack(">H", data[10:12])[0]
    ciaddr = data[12:16]
    chaddr = data[28 : 28 + hlen]
    opts = {}
    i = 240
    while i < len(data):
        code = data[i]
        if code == 0:
            i += 1
            continue
        if code == 255:
            break
        if i + 1 >= len(data):
            break
        n = data[i + 1]
        opts[code] = data[i + 2 : i + 2 + n]
        i += 2 + n
    typ = opts.get(53, b"\0")[0]
    return {"xid": xid, "flags": flags, "ciaddr": ciaddr, "chaddr": chaddr, "type": typ, "req_ip": opts.get(50), "server": opts.get(54)}


def reply(typ, req, ip, lease):
    b = bytearray(240 + 64)
    b[0] = 2  # BOOTREPLY
    b[1] = 1
    b[2] = 6
    b[4:8] = req["xid"]
    flags = 0x8000 if (req["ciaddr"] == b"\0\0\0\0" or req["flags"] & 0x8000) else 0
    struct.pack_into(">H", b, 10, flags)
    b[16:20] = ip_bytes(ip)
    b[20:24] = ip_bytes(SERVER)
    b[28 : 28 + len(req["chaddr"])] = req["chaddr"]
    b[236:240] = MAGIC
    pos = 240
    for code, val in (
        (53, bytes([typ])),
        (54, ip_bytes(SERVER)),
        (51, struct.pack(">I", lease)),
        (1, ip_bytes(MASK)),
        (3, ip_bytes(SERVER)),
        (58, struct.pack(">I", lease // 2)),
        (59, struct.pack(">I", lease * 7 // 8)),
    ):
        b[pos] = code
        b[pos + 1] = len(val)
        b[pos + 2 : pos + 2 + len(val)] = val
        pos += 2 + len(val)
    b[pos] = 255
    return bytes(b[: pos + 1])


def main():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", 67))
    leases = {}
    while True:
        data, _peer = s.recvfrom(2048)
        req = parse(data)
        if not req or req["type"] not in (1, 3, 8):
            continue
        if req.get("server") and req["server"] != ip_bytes(SERVER) and req["type"] == 3:
            continue
        mac = req["chaddr"]
        now = time.time()
        ip = None
        if mac in leases and leases[mac][1] > now:
            ip = leases[mac][0]
        if ip is None:
            for cand in range(POOL_FIRST, POOL_LAST + 1):
                used = {v[0] for v in leases.values() if v[1] > now}
                if f"192.168.77.{cand}" not in used:
                    ip = f"192.168.77.{cand}"
                    break
        if ip is None:
            continue
        leases[mac] = (ip, now + (LEASE if req["type"] != 8 else 3600))
        typ = 2 if req["type"] == 1 else 5
        packet = reply(typ, req, ip, LEASE if req["type"] != 8 else 3600)
        direct = req["ciaddr"] != b"\0\0\0\0" and not (req["flags"] & 0x8000)
        dst = socket.inet_ntoa(req["ciaddr"]) if direct else "192.168.77.255"
        s.sendto(packet, (dst, 68))


if __name__ == "__main__":
    main()
