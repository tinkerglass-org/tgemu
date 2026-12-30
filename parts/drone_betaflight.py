# SPDX-License-Identifier: AGPL-3.0-or-later
"""Betaflight's own SITL as the drone: fdm in, CRSF on UART1, telemetry back.

Settings: fix (False: the GPS talks without satellites), gps_hz, and which telemetry the CLI disables:
baro, vario, height, battery (the same keys as the stand-in), and betaflight_cli: more CLI lines. With flight = "quad" or
"replay" it runs the default IMU build and leaves the 10 Hz GPS reports to the flight; otherwise the scripted build, and this part
throttles fdm to gps_hz.
"""

import asyncio
import json
import math
import pathlib
import struct
import time
from typing import Any

import numpy as np

from chain import betaflight
from chain.part import HOST, Part, dial, udp
from chain.run import ports_for
from replay.pack import PACKED

part = Part()


def cli_extra(settings):
    lines = []
    if not settings.get("vario", True):
        lines.append("set telemetry_disabled_vario = ON")
    if not settings.get("height", True):
        lines.append("set telemetry_disabled_altitude = ON")
    if not settings.get("battery", True):
        lines += ["set telemetry_disabled_voltage = ON", "set telemetry_disabled_current = ON", "set telemetry_disabled_fuel = ON"]
    if not settings.get("baro", True):
        lines.append("set baro_hardware = NONE")
    if "log" in settings:  # a replay: the drone had its compass read with this
        with np.load(PACKED / f"{settings['log']}.npz") as log:
            lines.append(f"set mag_declination = {log['declination'] * 10:.0f}")
    return lines + settings.get("betaflight_cli", [])


def write_cli(work, settings):
    base = [line for line in betaflight.CLI.read_text().splitlines() if line.strip() and line.strip() != "save"]
    cli = work / "config.cli"
    cli.write_text("\n".join([*base, *cli_extra(settings), "save"]) + "\n")
    return cli


class Drone:
    def __init__(self):
        self.work = pathlib.Path(part.folder) / "betaflight"
        self.work.mkdir(parents=True, exist_ok=True)
        config = json.loads((pathlib.Path(part.folder) / "run.json").read_text())
        self.quad = config["parts"]["flight"]["word"] in ("quad", "replay")
        self.elf = betaflight.QUAD_ELF if self.quad else betaflight.ELF
        extra = ports_for(("state", "uart2", "pwm_raw", "rc"), False)
        self.ports = {
            "fdm": extra["state"],
            "uart": part.ports["uart"],
            "uart2": extra["uart2"],
            "pwm": part.ports["motor"],
            "pwm_raw": extra["pwm_raw"],
            "rc": extra["rc"],
        }
        self.out: Any = None
        self.sitl: Any = None
        self.last_gps = -1e9
        self.attitude_task = None
        self.ready = False
        self.sats = None

    async def probe(self):
        """Wait until SITL answers MSP on UART2: forwarding fdm before the FC has initialised crashed it."""
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            try:
                reader, writer = await asyncio.wait_for(dial(self.ports["uart2"]), 0.5)
                writer.write(b"$M<\x00\x6c\x6c")  # MSP_ATTITUDE (108)
                await writer.drain()
                try:
                    async with asyncio.timeout(0.5):
                        data = await reader.read(4096)
                except TimeoutError:
                    data = b""
                writer.close()
                if b"$M>" in data:
                    self.ready = True
                    return
            except (OSError, TimeoutError):
                pass
            await asyncio.sleep(0.1)
        raise RuntimeError("SITL did not answer MSP on UART2")

    async def deaf(self):
        """The serial ports that Betaflight says it could not open."""
        said = []
        for _ in range(100):
            said = [line for line in (self.work / "sitl.log").read_text(errors="replace").splitlines() if line.startswith("bind port")]
            if len(said) == 2:
                break
            await asyncio.sleep(0.05)
        return [line for line in said if "failed" in line]

    async def start(self):
        # On other ports: the serial link calls ours already, and Betaflight could then not listen on them when it really starts
        betaflight.configure(self.work, self.ports | ports_for(("uart", "uart2"), False), write_cli(self.work, part.set), elf=self.elf)
        for left in (2, 1, 0):
            self.sitl = await betaflight.start(self.work, self.ports, elf=self.elf)
            if not (deaf := await self.deaf()):
                break
            if not left:
                raise RuntimeError(f"Betaflight without a serial port: {deaf}")
            part.say(ev="again", why=deaf[0])
            self.sitl.kill()
            await self.sitl.wait()
        await self.probe()
        if part.set.get("log_attitude"):
            self.attitude_task = asyncio.create_task(self.poll_attitude())

    def got_fdm(self, data):
        if not self.ready:
            return
        sats = int(part.set.get("sats", 12))
        if sats != self.sats:
            (self.work / "tg_sats").write_text(f"{sats}\n")
            self.sats = sats
        if self.quad:
            if not part.set.get("fix", True):
                values = list(struct.unpack("<18d", data[:144]))
                if abs(values[15]) <= 90.0:
                    values[15] = 91.0  # report becomes the no-satellite sentinel
                    data = struct.pack("<18d", *values)
            self.out.sendto(data, (HOST, self.ports["fdm"]))
            return
        now = time.monotonic()
        values = list(struct.unpack("<18d", data[:144]))
        if now - self.last_gps >= 1 / part.set.get("gps_hz", 10):
            self.last_gps = now
            if part.set.get("fix", True):
                packet = data
            else:
                values[15] = 91.0  # sentinel: a report with no satellites
                packet = struct.pack("<18d", *values)
        else:
            values[14] = values[15] = 999.0  # out of range: not a report
            packet = struct.pack("<18d", *values)
        self.out.sendto(packet, (HOST, self.ports["fdm"]))

    async def poll_attitude(self):
        reader, writer = await dial(self.ports["uart2"])
        buffer = bytearray()
        try:
            while True:
                cycle = time.monotonic()
                writer.write(b"$M<\x00\x6c\x6c$M<\x00\x66\x66")  # MSP_ATTITUDE (108), MSP_RAW_IMU (102)
                await writer.drain()
                got_attitude = got_acc = False
                end = cycle + 0.05
                while time.monotonic() < end and not (got_attitude and got_acc):
                    try:
                        async with asyncio.timeout(max(0.002, end - time.monotonic())):
                            data = await reader.read(4096)
                    except TimeoutError:
                        break
                    if not data:
                        raise RuntimeError("UART2 closed")
                    buffer += data
                    while True:
                        start = buffer.find(b"$M>")
                        if start < 0 or len(buffer) < start + 5:
                            break
                        size, cmd = buffer[start + 3], buffer[start + 4]
                        if len(buffer) < start + 6 + size:
                            break
                        payload = bytes(buffer[start + 5 : start + 5 + size])
                        del buffer[: start + 6 + size]
                        if cmd == 108 and size >= 6:
                            roll, pitch = struct.unpack_from("<hh", payload)
                            yaw = struct.unpack_from("<h", payload, 4)[0]
                            part.say(
                                ev="betaflight",
                                t=round(time.monotonic() - part.set["start"], 5),
                                roll=roll / 10,
                                pitch=pitch / 10,
                                yaw=yaw % 360,
                            )
                            got_attitude = True
                        elif cmd == 102 and size >= 6:
                            acc = struct.unpack_from("<hhh", payload)
                            gyr = struct.unpack_from("<hhh", payload, 6) if size >= 12 else (0, 0, 0)
                            part.say(
                                ev="betaflight_acc",
                                t=round(time.monotonic() - part.set["start"], 5),
                                acc=list(acc),
                                g=round(math.sqrt(sum(v * v for v in acc)) / 256.0, 3),
                                gyro=list(gyr),
                            )
                            got_acc = True
                await asyncio.sleep(max(0.0, 0.02 - (time.monotonic() - cycle)))
        finally:
            writer.close()


async def main():
    drone = Drone()
    drone.out = await udp()
    await udp(drone.got_fdm, part.ports["fdm"])
    await drone.start()
    code = await drone.sitl.wait()
    raise RuntimeError(f"betaflight exited with {code}")


part.run(main)
