# SPDX-License-Identifier: AGPL-3.0-or-later
"""Betaflight's SITL on a busy computer: after the process stood still for 3 ms the motors must go on at once.

Its scheduler looked for the next cycle in a window of 12 us and slept over it, for up to 0.5 s; in that time the drone flew with
the last motor values and turned over (patches/betaflight-late.patch). A stop of 60 ms shows that this test sees a pause.
"""

import asyncio
import itertools
import os
import pathlib
import shutil
import signal
import statistics
import sys
import tempfile
import time

from chain import betaflight, crsf
from chain.alone import isolate
from chain.part import HOST, dial, every, udp
from chain.run import ports_for
from parts.flight_quad import Flight

STOPS = 100
MOST = 0.025  # s without motors after a stop of 3 ms; the flight's own step is 5 ms


async def pauses(pid, heard, stop, times):
    """The longest time without motor values around each stop."""
    out = []
    for _ in range(times):
        await asyncio.sleep(0.1)
        began = time.monotonic()
        os.kill(pid, signal.SIGSTOP)
        time.sleep(stop)  # noqa: ASYNC251  asyncio's own timer is too coarse
        os.kill(pid, signal.SIGCONT)
        await asyncio.sleep(0.1)
        near = [began, *(t for t in heard if t > began), time.monotonic()]
        out.append(max(b - a for a, b in itertools.pairwise(near)))
    return out


async def main(alone):
    ports = ports_for(("fdm", "uart", "uart2", "pwm", "pwm_raw", "rc"), alone)
    work = pathlib.Path(tempfile.mkdtemp(prefix="betaflight-late-"))
    betaflight.configure(work, ports, elf=betaflight.QUAD_ELF)
    heard = []
    out = await udp()
    await udp(lambda _: heard.append(time.monotonic()), ports["pwm"])
    sitl = await betaflight.start(work, ports, elf=betaflight.QUAD_ELF)
    flight = Flight({"seed": 1}, time.monotonic())

    def tick():
        flight.step(0.005)
        out.sendto(flight.packet(time.monotonic()), (HOST, ports["fdm"]))

    try:
        _, writer = await dial(ports["uart"])
        sticks = bytearray(crsf.rc([992, 992, 172, 992, 172, *[992] * 11]))
        sticks[0] = 0xC8
        await asyncio.sleep(3)  # it must have started before the first sensor values
        feeding = [asyncio.create_task(every(0.005, tick)), asyncio.create_task(every(0.02, lambda: writer.write(bytes(sticks))))]
        await asyncio.sleep(5)
        short, long = await pauses(sitl.pid, heard, 0.003, STOPS), await pauses(sitl.pid, heard, 0.06, 5)
        for task in feeding:
            task.cancel()
    finally:
        sitl.kill()
        await sitl.wait()
    bad = sum(p > MOST for p in short)
    print(
        f"{STOPS} stops of 3 ms: motors away for {statistics.median(short) * 1e3:.0f} ms at the median, {max(short) * 1e3:.0f} at most, "
        f"{bad} times over {MOST * 1e3:.0f}"
    )
    print(f"5 stops of 60 ms: {min(long) * 1e3:.0f} ms at least")
    wrong = bad > 2 or min(long) < 0.055
    if not wrong:
        shutil.rmtree(work)
    print("FAILED: ./tgemu setup betaflight puts patches/betaflight-late.patch in" if wrong else "all good")
    return int(wrong)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(isolate())))
