# SPDX-License-Identifier: AGPL-3.0-or-later
"""Running Betaflight's SITL build: its private ports, EEPROM setup and CLI on UART2."""

import asyncio
import ctypes
import os
import pathlib
import signal
import subprocess

from chain.part import dial
from chain.paths import BUILD, ROOT

ELF = BUILD / "betaflight/obj/main/betaflight_SITL.elf"
QUAD_ELF = BUILD / "betaflight-quad/obj/main/betaflight_SITL.elf"
CLI = ROOT / "parts/betaflight.cli"
PORTS = {
    "fdm": "SITL_UDP_STATE",
    "uart": "SITL_TCP_UART1",
    "uart2": "SITL_TCP_UART2",
    "pwm": "SITL_UDP_PWM",
    "pwm_raw": "SITL_UDP_PWM_RAW",
    "rc": "SITL_UDP_RC",
}


def pdeathsig():
    """Runs in the child before exec: SIGKILL when this process dies."""
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL) != 0:
        raise OSError(ctypes.get_errno(), "prctl")
    if os.getppid() == 1:
        os._exit(1)


def env(ports):
    return {**os.environ, **{var: str(ports[key]) for key, var in PORTS.items() if key in ports}}


def configure(workdir, ports, cli=CLI, elf=ELF):
    """Loads a CLI file once; eeprom.bin in workdir is what later starts read."""
    done = subprocess.run(
        [str(elf), "--config", str(cli)],
        cwd=workdir,
        env=env(ports),
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if done.returncode != 0 or not (pathlib.Path(workdir) / "eeprom.bin").exists():
        raise RuntimeError(f"betaflight --config failed ({done.returncode}):\n{done.stdout[-2000:]}")
    return done.stdout


async def start(workdir, ports, elf=ELF):
    log = open(pathlib.Path(workdir) / "sitl.log", "wb")
    process = await asyncio.create_subprocess_exec(
        "stdbuf",
        "-oL",
        "-eL",
        str(elf),
        cwd=workdir,
        env=env(ports),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=log,
        stderr=asyncio.subprocess.STDOUT,
        preexec_fn=pdeathsig,
    )
    log.close()
    return process


async def cli(port, *commands, wait=5.0):
    """Enters the CLI over an MSP UART (send '#'), runs commands, returns what each printed."""
    reader, writer = await dial(port)
    try:

        async def until(limit):
            data = b""
            async with asyncio.timeout(wait):
                while b"# " not in data and len(data) < limit:
                    data += await reader.read(4096)
            return data.decode("latin-1", "replace")

        writer.write(b"#")
        await writer.drain()
        await until(16384)
        printed = []
        for command in commands:
            writer.write(command.encode() + b"\n")
            await writer.drain()
            printed.append(await until(262144))
        return printed
    finally:
        writer.close()
