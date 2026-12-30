# SPDX-License-Identifier: AGPL-3.0-or-later
"""Betaflight SITL alone: scripted flight into fdm, CRSF sticks at 50 Hz on UART1, telemetry counted back."""

import asyncio
import contextlib
import itertools
import json
import math
import os
import pathlib
import struct
import sys
import tempfile
import time
from collections import defaultdict
from typing import Any

from chain import betaflight, crsf
from chain.alone import isolate
from chain.part import HOST, dial, every, udp
from chain.paths import ROOT
from chain.run import ports_for

THROTTLE, AUX1 = 2, 4
MID, LOW, HIGH = 992, 172, 1811
RC_STEP = 0.02
DISARMED_S = 60.0
RUN_S = 120.0
GPS_HZ = 10.0
POSITION_M = 2.0
ATTITUDE_DEG = 0.5
LAG_S = 0.25


def expected_attitude(quat):
    """imuUpdateEulerAngles() through rMat for the legacy simulator quaternion (imu.c lines 157-178)."""
    w, x, y, z = quat
    roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    up_x = 2 * (w * y - x * z)  # rMat[U][X] after the legacy sign flip at imu.c:177
    west_x = -2 * (x * y + w * z)  # rMat[W][X] after the legacy sign flip at imu.c:176
    north_x = 1 - 2 * (y * y + z * z)
    pitch = math.asin(max(-1, min(1, -up_x)))
    yaw = (-math.atan2(west_x, north_x)) % (2 * math.pi)
    return math.degrees(pitch), math.degrees(roll), ((math.degrees(yaw) + 180) % 360) - 180


def distance_m(a, b):
    dlat = (a["lat"] - b["lat"]) * 111320.0
    dlon = (a["lon"] - b["lon"]) * 111320.0 * math.cos(math.radians(b["lat"]))
    return math.hypot(dlat, dlon), abs(a["alt"] - b["alt"])


async def fly(alone):
    ports = ports_for(("fdm", "uart", "uart2", "pwm", "pwm_raw", "rc", "truth", "relay", "sight"), alone)
    work = pathlib.Path(tempfile.mkdtemp(prefix="betaflight-test-"))
    betaflight.configure(work, ports)
    fdm, truth = [], []
    relay: Any = None
    last_gps = -1e9

    def got_fdm(data):
        nonlocal last_gps
        now = time.monotonic()
        values = list(struct.unpack("<18d", data[:144]))
        fdm.append((now, tuple(values[7:11])))
        if now - last_gps >= 1 / GPS_HZ:
            last_gps = now
            packet = data
        else:  # out of range: sitl.c:441 skips the virtual GPS update
            values[14] = values[15] = 999.0  # lon, lat
            packet = struct.pack("<18d", *values)
        relay.sendto(packet, (HOST, ports["fdm"]))

    def got_truth(data):
        truth.append((time.monotonic(), json.loads(data)))

    relay = await udp(got_fdm, ports["relay"])
    await udp(got_truth, ports["truth"])
    sitl = await betaflight.start(work, ports)
    flight_err = open(work / "flight.err", "wb")
    config = {
        "ports": {"fdm": ports["relay"], "truth": ports["truth"], "sight": ports["sight"]},
        "set": {"start": time.monotonic(), "armed": False},
        "folder": str(work),
    }
    flight = await asyncio.create_subprocess_exec(
        sys.executable,
        str(ROOT / "parts/flight_scripted.py"),
        json.dumps(config),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=flight_err,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        preexec_fn=betaflight.pdeathsig,
    )
    frames = []
    arm_time = end_time = None
    try:
        reader, writer = await dial(ports["uart"])
        await asyncio.sleep(1.0)
        begin = time.monotonic()
        arm_at = begin + DISARMED_S
        end_at = begin + RUN_S

        async def receive():
            buffer = bytearray()
            while data := await reader.read(4096):
                buffer += data
                now = time.monotonic()
                for frame in crsf.frames(buffer):
                    frames.append((now, frame))

        async def sticks():
            nonlocal arm_time
            armed = False

            def tick():
                nonlocal armed, arm_time
                now = time.monotonic()
                if not armed and now >= arm_at:
                    armed = True
                    arm_time = now
                    assert flight.stdin
                    flight.stdin.write(b'{"armed": true}\n')
                channels = [MID] * 16
                channels[THROTTLE] = LOW
                channels[AUX1] = HIGH if armed else LOW
                frame = bytearray(crsf.rc(channels))
                frame[0] = 0xC8  # CRSF_ADDRESS_FLIGHT_CONTROLLER, what rx/crsf.c expects for 0x16
                writer.write(bytes(frame))

            await every(RC_STEP, tick)

        receive_task, sticks_task = asyncio.create_task(receive()), asyncio.create_task(sticks())
        await asyncio.sleep(max(0.0, end_at - time.monotonic()))
        end_time = time.monotonic()
        for task in (receive_task, sticks_task):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        writer.close()
    finally:
        for proc in (sitl, flight):
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if flight.stdin and not flight.stdin.is_closing():
            flight.stdin.close()
        flight_err.close()
        relay.close()
    return work, frames, (fdm, truth), (begin, arm_time, end_time)


def report(work, frames, samples, times):
    begin, arm_time, end_time = times
    fdm, truth = samples
    windows = {"disarmed": (begin, arm_time), "armed": (arm_time, end_time)}
    counts = {name: defaultdict(int) for name in windows}
    shown = {"disarmed": [], "armed": []}
    for t, frame in frames:
        for name, (lo, hi) in windows.items():
            if lo <= t < hi:
                counts[name][frame[2]] += 1
                shown[name].append((t, frame))
    seconds = {name: hi - lo for name, (lo, hi) in windows.items()}
    print(f"CRSF frames a second from Betaflight ({DISARMED_S:.0f} s disarmed, {RUN_S - DISARMED_S:.0f} s armed):")
    print(f"{'type':12s} {'disarmed/s':>10s} {'armed/s':>10s} {'frames d/a':>12s}")
    for kind in sorted(set(counts["disarmed"]) | set(counts["armed"])):
        name = crsf.NAMES.get(kind, f"0x{kind:02x}")
        a, b = counts["disarmed"][kind], counts["armed"][kind]
        print(f"{name:12s} {a / seconds['disarmed']:10.2f} {b / seconds['armed']:10.2f} {a:5d}/{b:<6d}")

    ok = []
    pos_err, alt_err, n_pos = 0.0, 0.0, 0
    att_worst, n_att, offsets = 0.0, 0, []
    modes = {"disarmed": set(), "armed": set()}
    for name, frames_in in shown.items():
        for t, frame in frames_in:
            if frame[2] == crsf.GPS:
                pos = crsf.position(frame)
                if pos["sats"] > 0:
                    near = [sample for stamp, sample in truth if t - 0.2 <= stamp <= t + 0.2]
                    flat, alt = min((distance_m(pos, tr) for tr in near), default=(math.inf, math.inf), key=lambda d: d[0])
                    pos_err, alt_err, n_pos = max(pos_err, flat), max(alt_err, alt), n_pos + 1
            elif frame[2] == crsf.ATTITUDE:
                got = [math.degrees(v) for v in crsf.attitude(frame)]
                near = [(stamp, sample) for stamp, sample in fdm if t - LAG_S <= stamp <= t + LAG_S]
                diffs = []
                for stamp, quat in near:
                    want = expected_attitude(quat)
                    err = max(abs(got[0] - want[0]), abs(got[1] - want[1]), abs((got[2] - want[2] + 180) % 360 - 180))
                    diffs.append((err, abs(stamp - t), stamp - t))
                if diffs:
                    err, _, lag = min(diffs)
                    att_worst, n_att = max(att_worst, err), n_att + 1
                    offsets.append(lag)
            elif frame[2] == crsf.MODE:
                if name == "armed" and t < arm_time + 0.5:
                    continue
                modes[name].add(crsf.text(frame))
    offsets.sort(key=abs)
    lag_ms = offsets[len(offsets) // 2] * 1000 if offsets else float("nan")
    print(f"position frames with satellites: {n_pos}; max horizontal error {pos_err:.2f} m; max altitude error {alt_err:.2f} m")
    stamps = sorted(t for t, _ in frames if begin <= t < end_time)
    gaps = [(b - a, a - begin) for a, b in itertools.pairwise(stamps)]
    if gaps:
        gap, at = max(gaps)
        print(f"frames {len(stamps)}; longest gap {gap:.2f} s at +{at:.1f} s")
    else:
        print("no frames received")
    print(f"attitude frames: {n_att}; worst pitch/roll/yaw error {att_worst:.3f} deg; median time offset {lag_ms:.1f} ms")
    print(f"mode texts: disarmed {sorted(modes['disarmed'])}, armed {sorted(modes['armed'])}")

    ok.append(("position within 2 m", n_pos > 0 and pos_err <= POSITION_M, f"max {pos_err:.2f} m over {n_pos} frames"))
    ok.append(("attitude follows", n_att > 0 and att_worst <= ATTITUDE_DEG, f"max {att_worst:.3f} deg over {n_att} frames"))
    dis_star = any(text.endswith("*") for text in modes["disarmed"])
    arm_none = bool(modes["armed"]) and not any("*" in text or text.startswith("!") for text in modes["armed"])
    ok.append(("mode loses * when armed", dis_star and arm_none, f"disarmed {sorted(modes['disarmed'])}, armed {sorted(modes['armed'])}"))
    ok.append(
        (
            "no magnetometer frames",
            not counts["disarmed"][0x12] and not counts["armed"][0x12],
            f"{counts['disarmed'][0x12]} disarmed, {counts['armed'][0x12]} armed",
        )
    )
    failed = False
    for name, passed, detail in ok:
        print(f"{'ok  ' if passed else 'FAIL'} {name}: {detail}")
        failed |= not passed
    if failed:
        print(f"workdir: {work}")
        print("SITL log tail:")
        print("\n".join((work / "sitl.log").read_text(errors="replace").splitlines()[-20:]))
    print(f"workdir: {work}")
    return 1 if failed else 0


async def main(alone):
    work, frames, samples, times = await fly(alone)
    return report(work, frames, samples, times)


sys.exit(asyncio.run(main(isolate())))
