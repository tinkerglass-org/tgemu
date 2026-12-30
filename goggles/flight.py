# SPDX-License-Identifier: AGPL-3.0-or-later
"""The goggles in a flight: the mod platform with its mods, for parts/goggles_platform.py. The radio's backpack
joins the hotspot of the Network mod, and what the emulator's Wi-Fi brings goes on from there.
"""

import pathlib
import socket
import sys
import threading
import time
from typing import Any

from chain.part import udp
from goggles import tg
from goggles.air import Client, socket_in
from goggles.build import RIG, VERSION
from goggles.machine import Machine
from goggles.seen import DATA

IMAGE = RIG / "images/one.tar"
ADDRESS, TELEMETRY, PICTURES = "192.168.4.1", 14550, 14560


class Goggles:
    """What a part knows of a program: poll(), None while it runs.

    apps: mods that are opened as a tap in the menu does. config: {mod: ["key=value", ...]}. install: ZIPs of mods to put on first."""

    def __init__(self, part, apps, config, install=()):
        if not IMAGE.exists():
            sys.exit("the goggles are not built: ./tgemu setup goggles")
        folder, video = pathlib.Path(part.folder), pathlib.Path(part.folder) / "video"
        ends = time.monotonic() + 15
        while part.set.get("rig_video", True) and not video.exists() and time.monotonic() < ends:
            time.sleep(0.05)
        self.part, self.apps, self.install = part, apps, install
        self.sender: Any = None
        own = folder / "goggles"
        if own.exists():  # switched on again: the last start keeps its logs
            own.rename(folder / f"goggles-{len(list(folder.glob('goggles-*'))) + 1}")
        own.mkdir()
        self.machine = m = Machine(own, uptime=None, image=IMAGE, video=video if video.exists() else None)
        m.boot()
        for mod, settings in {"network": ["portal=1"], **config}.items():
            if settings:
                m.sh(f"printf '%s\\n' {' '.join(settings)} > {DATA}/config/{mod}.conf", check=True)
        threading.Thread(target=self.open, daemon=True).start()

    def open(self):
        """Switches the mods on once the platform runs."""
        m = self.machine
        m.until(m.running, 60, "the mods")
        self.part.say(ev="rig", running=True, version=m.session().get("version"))
        if self.install:
            files = [str(pathlib.Path(file).expanduser().resolve()) for file in self.install]
            self.tg("install", f"--bundle={RIG}/bundle-{VERSION}.zip", *files, "--yes")
            m.until(m.running, 60, "the mods after the install")
        for app in self.apps:
            self.tg("dev", "open", app)
        sender = Client(m, "sender")
        while not (address := sender.join()):
            time.sleep(0.5)
        self.telemetry = sender.socket(socket.SOCK_DGRAM)
        self.sender = sender
        self.part.say(ev="rig", sender=address)

    def tg(self, *words):
        done = tg.run(self.machine, *words)
        said = (done.stdout + done.stderr).strip()[-200:]
        self.part.say(ev="rig", tg=" ".join(words[:3]), code=done.returncode, said=said)

    def poll(self):
        return self.machine.holder.poll()

    def armed(self, on):
        """As DJI's own link tells the goggles: a drone is there, and whether it is armed."""
        self.machine.ask(flight=f"1{int(on)}")

    def heard(self):
        """A socket that gets every IP packet that reaches the goggles over Wi-Fi, whichever mod it is for."""
        return socket_in(self.machine.holder.pid, "packet", "wlan0")

    def datagram(self, data):
        if self.sender:
            self.telemetry.sendto(data, (ADDRESS, TELEMETRY))

    async def wifi(self):
        """The emulator's Wi-Fi ends at one port of the run. From there on it is the sender's."""
        self.udp = await udp(self.datagram, self.part.ports["wifi"])
