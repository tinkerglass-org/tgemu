# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Wi-Fi between a PC and a program of the goggles that listens on TCP: both ways over the 5 GHz channel of chain/wifi5.py.

python -m apps.wifi_link --to PORT [--listen PORT] [--stalls calm|bad|60,3.5,0.7] [--stall-at 3 --stall-ms 600] [--seed 1]
"""

import argparse
import collections
import contextlib
import socket
import threading
import time

from chain.stalls import PRESETS, WAYS, Stalls
from chain.wifi5 import JITTER_MS, Channel

HOST = "127.0.0.1"
ROOM = 4 << 20  # bytes that wait for the air before the sender's own socket fills up


class Link:
    """One connection at a time, as the bridge serves one. A stall's time counts from the connection."""

    def __init__(self, to, listen=0, stalls=None, seed=1, once=(), jitter_ms=JITTER_MS):
        self.to, self.settings = to, (stalls, seed, tuple(once), jitter_ms)
        Stalls(stalls)  # a wrong setting fails here and not in a thread
        self.server = socket.create_server((HOST, listen))
        self.port = self.server.getsockname()[1]
        self.sockets = []
        self.connected = []  # when each came, in CLOCK_MONOTONIC as the programs' own times
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        for one in (self.server, *self.sockets):
            with contextlib.suppress(OSError):
                one.shutdown(socket.SHUT_RDWR)
            one.close()

    def _serve(self):
        with contextlib.suppress(OSError):
            while True:
                pc, _ = self.server.accept()
                try:
                    goggles = socket.create_connection((HOST, self.to))
                except OSError:
                    pc.close()
                    continue
                Connection(self, pc, goggles).run()


class Connection:
    def __init__(self, link, pc, goggles):
        stalls, seed, once, jitter = link.settings
        began = time.monotonic()
        link.connected.append(began)
        link.sockets = [pc, goggles]
        self.channel = Channel(Stalls(stalls, seed, began, [(began + at, ms) for at, ms in once]), seed, jitter)
        self.ends = {"there": (pc, goggles), "back": (goggles, pc)}
        self.changed = threading.Condition()
        self.arriving = {way: collections.deque() for way in WAYS}
        self.over = False
        for one in (pc, goggles):
            one.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def run(self):
        work = [threading.Thread(target=self._air, daemon=True)]
        work += [threading.Thread(target=one, args=(way,), daemon=True) for one in (self._read, self._write) for way in WAYS]
        for thread in work:
            thread.start()
        for thread in work:
            thread.join()

    def _end(self):
        with self.changed:
            self.over = True
            self.changed.notify_all()
        for one in self.ends["there"]:
            with contextlib.suppress(OSError):
                one.shutdown(socket.SHUT_RDWR)

    def _read(self, way):
        with contextlib.suppress(OSError):
            while data := self.ends[way][0].recv(1 << 18):
                with self.changed:
                    self.channel.put(way, time.monotonic(), data)
                    self.changed.notify_all()
                    self.changed.wait_for(lambda: self.over or self.channel.waiting[way] < ROOM)
        with self.changed:  # what is on its way still arrives
            self.changed.wait_for(lambda: self.over or not (self.channel.waiting[way] or self.arriving[way]))
        self._end()

    def _air(self):
        with self.changed:
            while not self.over:
                for at, way, data in self.channel.step(time.monotonic()):
                    self.arriving[way].append((at, data))
                self.changed.notify_all()
                turn = self.channel.next()
                self.changed.wait(None if turn is None else max(0.0, turn[0] - time.monotonic()))

    def _write(self, way):
        """Sleeps by itself: the wake-ups of the others must not make it late."""
        with contextlib.suppress(OSError):
            while True:
                with self.changed:
                    self.changed.wait_for(lambda: self.over or self.arriving[way])
                    if self.over:
                        return
                    at, data = self.arriving[way][0]
                time.sleep(max(0.0, at - time.monotonic()))
                self.ends[way][1].sendall(data)
                with self.changed:
                    self.arriving[way].popleft()
                    self.changed.notify_all()
        self._end()


def main():
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("--to", type=int, required=True, help="the program's port on this computer")
    options.add_argument("--listen", type=int, default=0, help="where the PC connects (default: any free port, printed)")
    options.add_argument("--stalls", default="calm", help=f"none, {', '.join(PRESETS)}, or a minute,median ms,spread")
    options.add_argument("--stall-at", type=float, help="one more, so many seconds after the connection")
    options.add_argument("--stall-ms", type=float, default=600)
    options.add_argument("--seed", type=int, default=1)
    chosen = options.parse_args()
    once = [] if chosen.stall_at is None else [(chosen.stall_at, chosen.stall_ms)]
    link = Link(chosen.to, chosen.listen, chosen.stalls, chosen.seed, once)
    print(link.port, flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        threading.Event().wait()


if __name__ == "__main__":
    main()
