# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ESP32 board's own firmware between the radio's USB port and the goggles' Wi-Fi."""

import asyncio
import ctypes
import hashlib
import os
import pathlib
import shutil
import signal
import struct

from chain.part import HOST, Part
from chain.paths import BUILD

FW = BUILD / "board/fw"
NETS = [("goggles", "goggles-pass", "127.0.0.1")]
AP = "goggles goggles-pass\n"
part = Part()


def die_with_parent():
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, signal.SIGKILL) != 0:
        raise OSError(ctypes.get_errno(), "prctl")
    if os.getppid() == 1:
        os._exit(1)


def encode(nets, tag=1000):
    blob = b"TXC1" + bytes([0]) + struct.pack("<IB", tag, len(nets))
    for net in nets:
        for value in net:
            b = value.encode()
            blob += bytes([len(b)]) + b
    return blob


def write_ap(state, hotspot):
    tmp = state / "ap.new"
    tmp.write_text(AP if hotspot else "")
    os.replace(tmp, state / "ap")


def setup(state, hotspot):
    """Fresh flash and random RTC memory on the run's first start; kept files after a crash restart."""
    if (state / "booted").exists():
        write_ap(state, hotspot)
        return True
    shutil.rmtree(state, ignore_errors=True)
    (state / "nvs").mkdir(parents=True)
    (state / "nvs/cfg").write_bytes(encode(NETS))
    body = bytearray(369)
    body[0], body[23], body[176:180] = 0xE9, 1, bytes([1, 1, 1, 1])
    (state / "slot0.bin").write_bytes(bytes(body) + hashlib.sha256(body).digest())
    write_ap(state, hotspot)
    (state / "booted").touch()
    return False


async def power_watch(path):
    """Tells the log which modem sleep the firmware picks (`wifi: ps 0|1|2` in its own output)."""
    pos, held, save = 0, "", None
    while True:
        await asyncio.sleep(0.1)
        try:
            with open(path, "rb") as f:
                f.seek(pos)
                data = f.read()
                pos = f.tell()
        except OSError:
            continue
        held += data.decode("latin-1", "replace")
        *lines, held = held.split("\n")
        for line in lines:
            if "wifi: ps " not in line:
                continue
            try:
                now = int(line.rsplit(" ", 1)[1])
            except ValueError:
                continue
            if now != save:
                save = now
                part.say(ev="board_power_save", save=now)


async def main():
    if not FW.exists():
        raise SystemExit(f"no {FW}: run ./tgemu setup board")
    state = pathlib.Path(part.folder) / "board"
    hotspot = bool(part.set.get("hotspot", True))
    restarted = setup(state, hotspot)
    env = {
        **os.environ,
        "SIM_DIR": str(state),
        "SIM_REASON": "4" if restarted else "1",
        "SIM_USB": f"127.0.0.1:{part.ports['usb_in']}",
        "SIM_TELEMETRY_PORT": str(part.ports["wifi_in"]),
        "SIM_STATE_PORT": str(part.ports["wifi_in"]),
        "SIM_PICTURE_PORT": str(part.ports["wifi_in"]),
    }
    pending_picture = 0
    screen = bool(part.set.get("screen"))

    async def picture_client(reader, writer):
        nonlocal pending_picture
        try:
            while data := await reader.read(65536):
                pending_picture += len(data)
        except (ConnectionError, OSError):
            pass
        writer.close()

    async def picture_report():
        nonlocal pending_picture
        while True:
            await asyncio.sleep(0.2)
            if pending_picture:
                part.say(ev="board_picture", bytes=pending_picture)
                pending_picture = 0

    server = None if screen else await asyncio.start_server(picture_client, HOST, part.ports["wifi_in"])
    log_path = state / "fw.log"
    log_file = open(log_path, "ab", buffering=0)
    process = await asyncio.create_subprocess_exec(
        str(FW),
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        preexec_fn=die_with_parent,
    )
    output = process.stdout
    if output is None:
        raise RuntimeError("board firmware has no output")

    async def relay():
        async for raw in output:
            line = raw.decode(errors="replace").rstrip("\n")
            log_file.write((line + "\n").encode("latin-1"))
            part.say(ev="board", line=line)

    async def watch_fw():
        code = await process.wait()
        raise RuntimeError(f"board firmware ended: {code}")

    part.changed = lambda new: write_ap(state, bool(part.set.get("hotspot", True))) if "hotspot" in new else None
    jobs = [asyncio.create_task(relay()), asyncio.create_task(watch_fw()), asyncio.create_task(power_watch(log_path))]
    if server is not None:
        jobs += [asyncio.create_task(picture_report()), asyncio.create_task(server.serve_forever())]
    try:
        await asyncio.gather(*jobs)
    finally:
        if server is not None:
            server.close()
        log_file.close()


part.run(main)
