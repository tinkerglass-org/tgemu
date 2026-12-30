# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles with TinkerGlass and its mods. DJI's own programs are stand-ins (goggles/ui).

The Network mod opens its hotspot. A sender joins it, as an ELRS backpack does, and the telemetry arrives on UDP 14550 for any mod.
Settings: apps (mods to open), mods ({mod: "key=value key=value"}), install (ZIPs of mods to put on first: docs/test-your-mod.md).
"""

import asyncio
import struct

from chain import crsf
from chain.part import Part
from goggles.flight import TELEMETRY, Goggles

UDP = 17
part = Part()


def payload(packet):
    """Of an IPv4 packet with telemetry in it, else nothing."""
    head = (packet[0] & 15) * 4
    if packet[9] != UDP or struct.unpack_from(">H", packet, head + 2)[0] != TELEMETRY:
        return b""
    return packet[head + 8 :]


async def main():
    config = {mod: words.split() for mod, words in part.set.get("mods", {}).items()}
    goggles = Goggles(part, part.set.get("apps", ["network"]), config, part.set.get("install", []))
    await goggles.wifi()
    while not goggles.sender and goggles.poll() is None:
        await asyncio.sleep(0.1)
    heard, armed = goggles.heard(), None

    def got():
        nonlocal armed
        frame = payload(heard.recv(2048))
        if not crsf.is_frame(frame) or frame[2] != crsf.MODE:
            return
        mode = crsf.text(frame)
        now = mode == "!FS!" or not mode.endswith(("*", "!", "?"))
        if now != armed:
            armed = now
            part.say(ev="rig", armed=armed)
            goggles.armed(armed)  # in place of DJI's own link, which tells the goggles that

    asyncio.get_running_loop().add_reader(heard, got)
    while goggles.poll() is None:
        await asyncio.sleep(0.2)
    raise RuntimeError("the goggles ended")


part.run(main)
