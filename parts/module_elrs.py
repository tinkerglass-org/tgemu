# SPDX-License-Identifier: AGPL-3.0-or-later
"""The radio's ELRS module: ELRS 4.1.0's tx_main on a simulated radio chip (TXSIM), and the air between the two.

Settings: distance in metres, obstacle in dB of extra loss, air (False: nothing gets through).
"""

import socket
import sys
import time

from chain import elrs
from chain.part import HOST, Part

part = Part()


def tell_air(new):
    if not {"distance", "obstacle", "air"} & set(new):
        return
    world.sendall(
        f"distance {part.set.get('distance', 5)}\nloss {part.set.get('obstacle', 0)}\nlink {int(part.set.get('air', True))}\n".encode()
    )


def dial_world():
    for _ in range(100):
        try:
            return socket.create_connection((HOST, part.ports["world"]))
        except OSError:
            time.sleep(0.05)
    sys.exit("the simulated air does not answer")


module = elrs.launch("tx", part, {0: f"listen:{part.ports['bay']}", 2: f"listen:{part.ports['world']}"})
world = dial_world()
tell_air({"air": True})
part.changed = tell_air
part.listen()
sys.exit(module.wait())
