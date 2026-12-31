# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checks the numbers of the Wi-Fi model in chain/wires.py, and its use in a run."""

import asyncio
import itertools
import json
import random
import shutil
import sys
import tempfile
import time

from chain import run, trace
from chain.alone import isolate
from chain.stalls import Stalls


class Sink:
    """The far end of a TCP connection that takes everything."""

    def is_closing(self):
        return False

    def write(self, _):
        pass

    async def drain(self):
        pass


async def sent(w, late):
    """300 packets that all wait to be sent, in a process that is `late` now and then: how long that takes, and their airtime."""
    loop = asyncio.get_running_loop()
    w.air_free, since = 0, loop.time()
    began, free = since, 0.0
    airtime = w.airtime

    def counted(*args):
        nonlocal free
        air = airtime(*args)
        free += air
        return air

    w.airtime = counted
    for i in range(300):
        since = await w.cast_send(bytes(1034), Sink(), since)
        if i % 30 == 0:
            time.sleep(late)  # noqa: ASYNC251  the whole process stands still, as on a busy computer
    w.airtime = airtime
    return loop.time() - began, free


def pure():
    folder = tempfile.mkdtemp(prefix="tgemu-wifi-")
    sys.argv = ["wires.py", json.dumps({"ports": {}, "set": {"start": time.monotonic()}, "folder": folder})]
    from chain import wires
    from chain.wires import Wifi

    w = Wifi()
    wrong = []

    def check(name, cond, detail=""):
        print(f"{'ok  ' if cond else 'FAIL'} {name}{': ' + detail if detail else ''}")
        if not cond:
            wrong.append(name)

    check("old wire by default", not w.model_on)
    wires.part.set.update({"wifi_signal": -60})
    w.configure()
    check("signal turns the model on", w.model_on)
    # loss grows with the packet's length
    wires.part.set.update({"wifi_len_loss": [17, 20, 72, 94]})
    w.configure()
    want_len = {32: 0.17, 200: 0.20, 600: 0.72, 1400: 0.94, 1034: 0.72 + (1034 - 600) / 800 * 0.22}
    got_len = {size: round(w.length_loss(size), 6) for size in want_len}
    check(
        "length loss at the measured sizes and between",
        all(abs(got_len[s] - round(v, 6)) < 1e-6 for s, v in want_len.items()),
        f"{got_len}",
    )
    _threshold, _rate, _ndbps, mode, _label = w.rate()
    check(
        "a larger packet loses more often",
        w.per(_threshold, mode, 32) < w.per(_threshold, mode, 600) < w.per(_threshold, mode, 1400),
        f"{w.per(_threshold, mode, 32):.3f} < {w.per(_threshold, mode, 600):.3f} < {w.per(_threshold, mode, 1400):.3f}",
    )
    wires.part.set.update({"wifi_len_loss": [0, 0, 0, 0]})
    w.configure()
    check("good minutes lose nothing by length", w.length_loss(1400) == 0.0)
    rates = [
        (-60, "HT20 MCS7", 65.0),
        (-74, "HT20 MCS7", 65.0),
        (-76, "HT20 MCS5", 52.0),
        (-85, "HT20 MCS3", 26.0),
        (-90, "HT20 MCS1", 13.0),
        (-94, "11b 2M", 2.0),
        (-99, "11b 1M", 1.0),
    ]
    got = []
    for signal, label, rate in rates:
        w.signal = signal
        _threshold, got_rate, _ndbps, _mode, got_label = w.rate()
        got.append((signal, got_label, got_rate))
        if (got_label, got_rate) != (label, rate):
            wrong.append(f"rate at {signal}: {got_label} {got_rate}")
    check("rate by signal (datasheet thresholds)", got == [(s, label, rate) for s, label, rate in rates], str(got))
    w.signal = -60
    w.busy = 0
    w.burst_rate = w.burst_ms = 0
    random.seed(3)
    unicast = w.airtime(1000, "udp")
    broadcast = w.airtime(1000, "udp", broadcast=True)
    check(
        "broadcast at 1 Mbps is slower than HT20 unicast",
        broadcast > 20 * unicast,
        f"unicast {unicast * 1000:.2f} ms, broadcast {broadcast * 1000:.2f} ms",
    )

    async def live_model():
        loop = asyncio.get_running_loop()
        random.seed(4)
        w.burst_rate, w.burst_ms = 1.0, 500.0
        w.bursts.clear()
        w.next_burst = loop.time() - 0.05
        w.busy = 0
        w.air_free = 0
        dropped = 0
        for _ in range(20):
            deliver, _end, drop = w.reserve(20, "udp")
            dropped += bool(drop and deliver is None)
            w.next_burst = loop.time() + 100.0
            w.bursts.clear()
            w.bursts.append((loop.time() - 0.05, loop.time() + 0.5))
        check("a long interference burst drops UDP after its retries", dropped >= 19, f"dropped {dropped}/20")
        w.burst_rate = w.burst_ms = 0
        w.bursts.clear()
        w.busy = 0
        random.seed(5)
        w.air_free = 0
        start = loop.time()
        for _ in range(40):
            w.reserve(100, "udp")
        free = (w.air_free - start) / 40
        w.busy = 50
        random.seed(5)
        w.air_free = 0
        start = loop.time()
        for _ in range(40):
            w.reserve(100, "udp")
        busy = (w.air_free - start) / 40
        check("busy channel makes a frame take longer", busy > 1.7 * free, f"free {free * 1000:.3f} ms, busy 50 % {busy * 1000:.3f} ms")
        w.busy = 0
        w.air_free, start = 0, loop.time()
        w.stalls = Stalls(None, start=start, once=[(start, 300)])
        fates = [w.reserve(100, "udp") for _ in range(30)]
        at = [deliver for deliver, _, drop in fates if not drop]
        check(
            "a stall of 300 ms delays UDP and loses none of it",
            len(at) == 30 and at == sorted(at) and at[0] - start >= 0.3 and at[-1] - start < 0.35,
            f"{len(at)} of 30, {(at[0] - start) * 1000:.0f} to {(at[-1] - start) * 1000:.0f} ms" if at else "none",
        )
        w.stalls = Stalls(None)
        check("what waits one way leaves the air to the other", w.reserve(100, "tcp", way="back")[0] - start < 0.1)
        w.held = dict.fromkeys(w.held, 0.0)
        taken, due = await sent(w, late=0.004)
        check(
            "a computer that is 4 ms late does not make the channel slower",
            0.9 * due < taken < 1.2 * due,
            f"300 packets in {taken:.3f} s, their airtime is {due:.3f} s",
        )
        real, w.reserve = w.reserve, lambda size, kind, broadcast=False, since=None, way="there": Wifi.reserve(w, size, kind)
        taken, due = await sent(w, late=0.004)
        w.reserve = real
        check("and one counted from the wake-up is caught", taken > 1.5 * due, f"{taken:.3f} s for {due:.3f} s")

    asyncio.run(live_model())
    wires.log.close()
    shutil.rmtree(folder, ignore_errors=True)
    return wrong


async def live():
    changes = {"wifi_signal": -84, "wifi_busy": 30, "wifi_bursts": [5.0, 50.0]}
    async with run.running("standins", changes, alone=True) as going:
        await asyncio.sleep(12)
        folder = going.folder
    frames = [e for e in trace.read(folder / "log.jsonl") if e.get("hop") == "wifi" and e.get("type") in trace.DRONE]
    lost = sum(e["drop"] == "loss" for e in frames)
    good = 0 < lost < len(frames) / 2
    print(f"{'ok  ' if good else 'FAIL'} a run at -84 dBm, 30 % busy, 5 bursts of 50 ms a second: {lost} of {len(frames)} frames lost")
    wrong = [] if good else ["live"]
    async with run.running("standins", {"wifi_stall_at": [6, 800]}, alone=True) as going:
        await asyncio.sleep(9)
        folder = going.folder
    frames = [e for e in trace.read(folder / "log.jsonl") if e.get("hop") == "wifi" and e.get("type") in trace.DRONE]
    times = [e["t"] for e in frames]
    gap, at = max((b - a, a) for a, b in itertools.pairwise(times))
    good = 0.7 < gap < 0.95 and 5.8 < at < 6.1 and not any(e["drop"] for e in frames)
    print(f"{'ok  ' if good else 'FAIL'} a stall of 800 ms after 6 s of a run: nothing for {gap * 1000:.0f} ms at {at:.1f} s, none lost")
    return wrong if good else [*wrong, "stall"]


if __name__ == "__main__":
    isolate()
    bad = pure() + asyncio.run(live())
    print("all good" if not bad else "FAILED")
    raise SystemExit(0 if not bad else 1)
