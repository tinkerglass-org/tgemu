# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every part shares: its settings, the control lines on its standard input, and what it says.

A part is started as `python parts/NAME.py '{"ports": {...}, "set": {...}}'`. Each line on its standard input is one
JSON object of changed settings; every part gets all of them and uses its own. A line it prints goes into the log.
When its standard input closes, it ends.
"""

import asyncio
import faulthandler
import json
import os
import signal
import sys
import threading
import traceback
from collections.abc import Callable

HOST = "127.0.0.1"


class Part:
    def __init__(self):
        faulthandler.register(signal.SIGUSR1)  # kill -USR1: where it stands, into NAME.txt of the run
        config = json.loads(sys.argv[1])
        self.ports, self.set, self.folder = config["ports"], config["set"], config["folder"]
        self.changed: Callable[[dict], object] = lambda new: None

    def say(self, **what):
        print(json.dumps(what), flush=True)

    def listen(self, loop=None):
        """Reads the control lines on a thread; `changed` runs in the loop, if there is one."""

        def read():
            for line in sys.stdin:
                new = json.loads(line)
                self.set.update(new)
                loop.call_soon_threadsafe(self.changed, new) if loop else self.changed(new)
            os._exit(0)

        threading.Thread(target=read, daemon=True).start()

    def run(self, main):
        async def start():
            self.listen(asyncio.get_running_loop())
            try:
                await main()
            except Exception:  # never inside "async with server": leaving that waits for the connections, for ever
                traceback.print_exc()
                os._exit(1)

        asyncio.run(start())


async def dial(port):
    """Connects, and keeps trying until somebody listens."""
    while True:
        try:
            return await asyncio.open_connection(HOST, port)
        except OSError:
            await asyncio.sleep(0.1)


class Datagrams(asyncio.DatagramProtocol):
    def __init__(self, got):
        self.got = got

    def datagram_received(self, data, addr):
        self.got(data)


async def udp(got=None, port=0):
    """A socket on `port` whose datagrams go to `got`; send with .sendto(data, (HOST, port))."""
    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        lambda: Datagrams(got or (lambda _: None)), local_addr=(HOST, port)
    )
    return transport


async def every(seconds, tick):
    """Calls tick at a steady rate. After a stall it goes on from now instead of catching up."""
    loop = asyncio.get_running_loop()
    due = loop.time()
    while True:
        tick()
        due = max(due + seconds, loop.time() - seconds)
        await asyncio.sleep(due - loop.time())
