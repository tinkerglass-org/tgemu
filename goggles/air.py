# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who joins the goggles' hotspot: a phone, a PC, an ELRS backpack, each a network of its own. The Wi-Fi between them is a cable; what
runs over it, from DHCP on, is real. goggles/ui/wifi_card.c stands in for hostapd and its card.
"""

import os
import pathlib
import re
import socket
import subprocess
import tempfile

# What a scan finds, strongest last: (2.4 GHz channel, dBm, where the second half of a 40 MHz one is, name). All made up.
AROUND = {
    "none": [],
    "neighbour": [(3, -45, "above", "next door")],
    "crowded": [(1 + n % 2, -84 + n % 10, "none", f"hall {n}") for n in range(100)]
    + [(3 + n % 5, -70 + n % 30, "none", f"stage {n}") for n in range(100)],
}


def around(networks, takes_ms=None):
    """The text of the goggles' /dev/networks, for `iw scan`. takes_ms: another time than on the goggles."""
    lines = ([f"takes {takes_ms} ms"] if takes_ms else []) + [
        f"{2407 + 5 * ch} {dbm} {second} {name}" for ch, dbm, second, name in networks
    ]
    return "".join(f"{line}\n" for line in lines)


LEASE = """#!/bin/sh
case "$1" in
deconfig) ip addr flush dev $interface ;;
bound|renew) ip addr flush dev $interface; ip addr add $ip/$mask dev $interface; ip route replace default via $router dev $interface ;;
esac
"""
SEND = """
import socket, sys
kind, *card = sys.argv[1:]
if kind == "packet":
    made = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(0x0800))
    made.bind((card[0], 0x0800))
else:
    made = socket.socket(socket.AF_INET, socket.SOCK_STREAM if kind == "stream" else socket.SOCK_DGRAM)
socket.send_fds(socket.socket(fileno=0), [b"x"], [made.fileno()])
"""


def inside(pid):
    """Before a command: it runs in the network of that process."""
    return ["nsenter", "-t", str(pid), "-U", "--preserve-credentials", "-n", "--"]


def socket_in(pid, *kind):
    """A socket of this process in the network of that one: "stream", "datagram", or "packet" and a card, for all that comes in there."""
    here, there = socket.socketpair()
    subprocess.run([*inside(pid), "/usr/bin/python3", "-c", SEND, *kind], stdin=there.fileno(), check=True)
    _, fds, _, _ = socket.recv_fds(here, 1, 1)
    return socket.socket(fileno=fds[0])


class Client:
    def __init__(self, machine, name="phone"):
        self.machine, self.name = machine, name
        # it lives as long as its standard input
        self.process = subprocess.Popen([*self.goggles(), "unshare", "-n", "cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        self.port = f"air{self.process.pid}"  # no other has it, whoever else makes some
        own = f"/proc/{self.process.pid}/ns/net"
        machine.until(
            lambda: os.readlink(own) not in (os.readlink("/proc/self/ns/net"), os.readlink(f"/proc/{machine.holder.pid}/ns/net")), 5, name
        )
        self.in_goggles(f"ip link add {self.port} type veth peer name eth0 netns {self.process.pid} && ip link set {self.port} up")
        self.run("ip", "link", "set", "lo", "up")
        self.run("ip", "link", "set", "eth0", "up")
        self.plug()

    def goggles(self):
        return inside(self.machine.holder.pid)

    def in_goggles(self, line):
        subprocess.run([*self.goggles(), "sh", "-c", line], check=True)

    def plug(self):
        """Within reach of the goggles' card."""
        self.in_goggles(f"ip link set {self.port} master wlan0")

    def argv(self, *words):
        return [*inside(self.process.pid), *map(str, words)]

    def run(self, *words, seconds=20, check=False):
        return subprocess.run(self.argv(*words), capture_output=True, text=True, timeout=seconds, check=check)

    def join(self):
        """Asks the goggles for an address, as every device does. The address, or None."""
        with tempfile.TemporaryDirectory() as folder:
            script = pathlib.Path(folder) / "lease"
            script.write_text(LEASE)
            script.chmod(0o755)
            self.run("busybox", "udhcpc", "-i", "eth0", "-n", "-q", "-t", "8", "-T", "1", "-s", script)
        got = re.search(r"inet ([\d.]+)", self.run("ip", "-4", "addr", "show", "dev", "eth0").stdout)
        return got and got[1]

    def socket(self, kind=socket.SOCK_STREAM):
        """A socket of this process in that network."""
        return socket_in(self.process.pid, "stream" if kind == socket.SOCK_STREAM else "datagram")

    def leave(self):
        self.process.communicate()
