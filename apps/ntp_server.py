#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small RFC 4330 NTP server for the network tests (chronyd refuses to start as a server in a
user namespace: its privilege drop cannot open its own config). Echoes the request's transmit
stamp, answers version 4 mode 4 with the current time. Run inside the router netns:
    python3 apps/ntp_server.py ADDRESS PORT
"""

import socket
import struct
import sys
import time

NTP_EPOCH = 2208988800


def stamp(ms):
    sec = ms // 1000 + NTP_EPOCH
    frac = ((ms % 1000) * (1 << 32)) // 1000
    return struct.pack(">II", sec & 0xFFFFFFFF, frac)


def main():
    addr = sys.argv[1] if len(sys.argv) > 1 else "162.159.200.123"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 123
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((addr, port))
    while True:
        req, peer = s.recvfrom(128)
        if len(req) < 48:
            continue
        vn = (req[0] >> 3) & 7
        mode = req[0] & 7
        if mode != 3:
            continue
        now = int(time.time() * 1000)
        b = bytearray(48)
        b[0] = (0 << 6) | (max(3, min(4, vn)) << 3) | 4
        b[1] = 3  # stratum
        b[2] = 6  # poll
        b[3] = 0xEC  # precision -20
        b[12:16] = b"LOCL"
        b[16:24] = stamp(now - 2)
        b[24:32] = req[40:48]  # originate = client's transmit
        b[32:40] = stamp(now)  # receive
        b[40:48] = stamp(now)  # transmit
        s.sendto(bytes(b), peer)


if __name__ == "__main__":
    main()
