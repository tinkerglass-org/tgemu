# SPDX-License-Identifier: AGPL-3.0-or-later
"""A network of its own for a run: a namespace with nothing but 127.0.0.1.

Not only tidy. A program that watches the computer may call every new listening port, and
both ELRS's simulated serial ports and Betaflight's SITL take the newest caller for the wire: the link then dies for good.
"""

import fcntl
import os
import socket
import struct
import sys

SIOCSIFFLAGS, IFF_UP = 0x8914, 1


def isolate():
    """Moves this process, and what it starts, into its own network. Before any thread is started."""
    uid, gid = os.getuid(), os.getgid()
    try:
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except OSError as error:
        print(f"no network of its own ({error.strerror}): other programs here can disturb the run", file=sys.stderr)
        return False
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w") as f:
            f.write(text)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        fcntl.ioctl(s, SIOCSIFFLAGS, struct.pack("16sh14x", b"lo", IFF_UP))
    return True
