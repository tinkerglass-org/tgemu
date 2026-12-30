# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the radio: sticks 500 times a second, and the ELRS settings.

pilot = true: chain.pilot flies in ANGLE mode with the flight's true position from the log. Else the throttle is low and the arm switch
goes off and on until the telemetry says armed, as Betaflight does not arm on a switch that was on at its first frame.
record_crsf_attitude = true logs each attitude frame that arrives as ev=crsf_attitude.
"""

import asyncio
import math
import time

from chain import crsf
from chain.part import Part, dial
from chain.pilot import HIGH, LOW, MID, made, watch
from chain.settings import Settings

TIMING = 0x10
ALIVE = 0.5  # s: a module that was silent for longer started again
part = Part()
LINK = {"Packet Rate": "packet_rate", "Switch Mode": "switch_mode", "Telem Ratio": "ratio", "Max Power": "max_power", "Dynamic": "dynamic"}


class Radio:
    def __init__(self):
        self.module = None
        self.heard = self.shift = self.alive = 0.0
        self.born = time.monotonic()
        self.flight_armed = False
        self.settings = Settings(self.to_module)
        self.changed = asyncio.Event()
        self.pilot = made(
            part.set,
            self,
            part.say,
            float(part.set.get("arm_delay", 3.0)),
            float(part.set.get("hover_seconds", 10.0)),
            int(part.set.get("pilot_cycles", 0)),
        )

    def to_module(self, data):
        if self.module and not self.module.is_closing():
            self.module.write(data)

    async def mixer(self):
        """Every 2 ms, moved by what the module asks for in its timing frames, as EdgeTX does (syncStatus)."""
        loop = asyncio.get_running_loop()
        due = loop.time()
        while True:
            self.sticks()
            shift, self.shift = max(-0.001, min(0.001, self.shift)), 0.0
            due = max(due + 0.002 + shift, loop.time() - 0.002)
            await asyncio.sleep(due - loop.time())

    def sticks(self):
        if part.set.get("pilot"):
            channels = self.pilot.channels(time.monotonic())
        else:
            want = bool(part.set.get("armed"))
            if want and self.flight_armed:
                arm = True
            elif want:
                arm = (time.monotonic() - self.born) % 2.5 >= 0.4
            else:
                arm = False
            channels = [MID, MID, LOW, MID] + [LOW] * 12
            channels[4] = HIGH if arm else LOW
        self.to_module(crsf.rc(channels))

    async def telemetry(self):
        while True:
            reader, self.module = await dial(part.ports["bay_in"])
            buffer = bytearray()
            while data := await reader.read(4096):
                buffer += data
                if time.monotonic() - self.alive > ALIVE:
                    self.to_module(crsf.model_id(0))
                self.alive = time.monotonic()
                for frame in crsf.frames(buffer):
                    self.settings.got(frame)
                    if frame[2] == crsf.HANDSET and frame[5] == TIMING:
                        self.shift = int.from_bytes(frame[10:14], "big", signed=True) / 1e7
                    if frame[2] in crsf.FROM_DRONE:
                        self.heard = time.monotonic()
                    if frame[2] == crsf.MODE:
                        self.flight_armed = not crsf.text(frame).endswith(("*", "!", "?"))
                    if frame[2] == crsf.ATTITUDE and part.set.get("record_crsf_attitude"):
                        pitch, roll, yaw = crsf.attitude(frame)
                        part.say(
                            ev="crsf_attitude",
                            roll=round(math.degrees(roll), 3),
                            pitch=round(math.degrees(pitch), 3),
                            yaw=round(math.degrees(yaw), 3),
                        )

    async def keep_settings(self):
        """Reads the module's settings once, then writes those that differ from the scenario's."""
        while True:
            try:
                part.say(ev="module", name=await self.settings.load())
                break
            except TimeoutError:
                continue
        while True:
            self.changed.clear()
            for name, key in LINK.items():
                if key not in part.set or name not in self.settings.known:
                    continue
                try:
                    part.say(ev="setting", name=name, value=await self.settings.put(name, part.set[key]))
                except (TimeoutError, ValueError) as error:
                    part.say(ev="trouble", text=str(error))
            await self.changed.wait()


async def main():
    radio = Radio()
    part.changed = lambda new: radio.changed.set() if set(new) & set(LINK.values()) else None
    jobs = [radio.telemetry(), radio.mixer(), radio.keep_settings()]
    if part.set.get("pilot"):
        jobs.append(watch(part, radio.pilot))
    await asyncio.gather(*jobs)


part.run(main)
