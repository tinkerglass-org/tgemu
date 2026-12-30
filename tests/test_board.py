# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs the board firmware with simulated USB (TCP) and Wi-Fi, and checks what comes out."""

import asyncio
import contextlib
import hashlib
import math
import os
import pathlib
import shutil
import socket
import struct
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from chain import crsf  # noqa: E402
from chain.alone import isolate  # noqa: E402
from chain.paths import BUILD  # noqa: E402

FW = BUILD / "board/fw"
TESTS = BUILD / "board/test"
NETS = [("goggles", "goggles-pass", "127.0.0.1")]
AP = "goggles goggles-pass\n"


def encode(nets, tag=1000):
    blob = b"TXC1" + bytes([0]) + struct.pack("<IB", tag, len(nets))
    for net in nets:
        for value in net:
            b = value.encode()
            blob += bytes([len(b)]) + b
    return blob


def write_state(name, nets, ap=""):
    folder = TESTS / name
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "nvs").mkdir(parents=True)
    (folder / "nvs/cfg").write_bytes(encode(nets))
    body = bytearray(369)
    body[0], body[23], body[176:180] = 0xE9, 1, bytes([1, 1, 1, 1])
    (folder / "slot0.bin").write_bytes(bytes(body) + hashlib.sha256(body).digest())
    with open(folder / "ap", "w") as f:
        f.write(ap)
    return folder


def write_ap(folder, text):
    tmp = folder / "ap.new"
    tmp.write_text(text)
    os.replace(tmp, folder / "ap")


def state(armed=False, link=0, battery=79):
    ch5 = 1024 if armed else -1024
    return crsf.packet(crsf.STATE, struct.pack("<hBB", ch5, link, battery))


def gps_frame(n):
    return crsf.frame(crsf.GPS, struct.pack(">iiHHHB", 370000000 + n, -1220000000 + n, 100, 9000, 1000 + n, 12))


def attitude_frame(n):
    return crsf.frame(crsf.ATTITUDE, struct.pack(">hhh", n * 10, 20, 30))


async def wait_until(check, limit, interval=0.02):
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while loop.time() < end:
        if check():
            return True
        await asyncio.sleep(interval)
    return False


class Board:
    def __init__(self, folder, env=None):
        self.folder = folder
        self.env = {**os.environ, "SIM_DIR": str(folder), "SIM_REASON": "1", **(env or {})}
        self.lines: list[str] = []
        self.process: Any = None
        self.reader: Any = None

    async def start(self):
        self.process = await asyncio.create_subprocess_exec(
            str(FW), env=self.env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        while raw := await self.process.stdout.readline():
            self.lines.append(raw.decode(errors="replace"))

    def mark(self):
        return len(self.lines)

    def text(self, since=0):
        return "".join(self.lines[since:])

    async def wait(self, needle, limit, since=0):
        end = asyncio.get_running_loop().time() + limit
        while asyncio.get_running_loop().time() < end:
            if needle in self.text(since):
                return True
            await asyncio.sleep(0.02)
        return False

    async def stop(self):
        if self.process.returncode is None:
            self.process.kill()
        await self.process.wait()
        await self.reader


class Sink(asyncio.DatagramProtocol):
    def __init__(self):
        self.got = []
        self.times = []

    def datagram_received(self, data, addr):
        self.got.append(data)
        self.times.append(asyncio.get_running_loop().time())


class Radio:
    def __init__(self, close_first=False):
        self.close_first = close_first
        self.connections = 0
        self.armed = False
        self.link = 0
        self.paused = False
        self.writer = None
        self.connected = asyncio.Event()
        self.from_board = bytearray()
        self.tasks = []
        self.on_data = None

    async def handle(self, reader, writer):
        self.connections += 1
        if self.close_first and self.connections == 1:
            writer.close()
            await writer.wait_closed()
            return
        self.writer = writer
        writer.transport.set_write_buffer_limits(high=16384, low=8192)
        self.connected.set()
        self.tasks.append(asyncio.create_task(self.read_loop(reader)))
        self.tasks.append(asyncio.create_task(self.state_loop(writer)))

    async def read_loop(self, reader):
        try:
            while data := await reader.read(4096):
                self.from_board += data
                if self.on_data is not None:
                    self.on_data(data)
        except (ConnectionError, OSError):
            pass

    async def state_loop(self, writer):
        try:
            while not writer.is_closing():
                if not self.paused:
                    writer.write(state(self.armed, self.link))
                    await writer.drain()
                await asyncio.sleep(0.2)
        except (ConnectionError, OSError):
            pass

    async def send(self, data):
        if self.writer is None or self.writer.is_closing():
            return False
        try:
            self.writer.write(data)
            await self.writer.drain()
            return True
        except (ConnectionError, OSError):
            return False

    async def telemetry(self, frame):
        return await self.send(crsf.packet(crsf.TELEMETRY, frame))

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.writer is not None:
            self.writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await self.writer.wait_closed()


class ScreenStream:
    """The fake radio's screen: HELLO, 300 raw tiles and FRAME_END, paced at `rate` bytes a second."""

    TILES = 300

    def __init__(self, radio, rate=1_000_000):
        self.radio = radio
        self.rate = rate
        self.streaming = False
        self.cmd = bytearray()
        self.task = None
        self.bytes_sent = 0
        self.tiles_sent = 0
        self.frames = 0
        self.hello = crsf.packet(0, struct.pack("<BHHBB", 1, 480, 320, 32, 16))
        pixels = bytes(1024)
        self.tiles = [crsf.packet(1, bytes([col, row, 0]) + pixels) for row in range(20) for col in range(15)]

    def feed(self, data):
        for b in data:
            if self.streaming:
                self.stop()
            elif b == 10:
                cmd = bytes(self.cmd)
                self.cmd.clear()
                if cmd.strip() == b"screen":
                    self.start()
            elif b == ord("q") and not self.cmd:
                pass
            else:
                self.cmd.append(b)

    def start(self):
        self.stop()
        self.streaming = True
        self.task = asyncio.create_task(self.run())

    def stop(self):
        if self.task is not None:
            self.task.cancel()
            self.task = None
        self.streaming = False

    async def run(self):
        writer = self.radio.writer
        if writer is None:
            return
        loop = asyncio.get_running_loop()
        next_due = loop.time()
        frame = 1
        try:
            writer.write(self.hello)
            self.bytes_sent += len(self.hello)
            await writer.drain()
            next_due += len(self.hello) / self.rate
            while not writer.is_closing():
                for start in range(0, len(self.tiles), 4):
                    batch = self.tiles[start : start + 4]
                    now = loop.time()
                    if next_due > now:
                        await asyncio.sleep(next_due - now)
                    elif next_due < now:
                        next_due = now
                    for tile in batch:
                        writer.write(tile)
                    self.bytes_sent += sum(map(len, batch))
                    self.tiles_sent += len(batch)
                    await writer.drain()
                    next_due += sum(map(len, batch)) / self.rate
                end = crsf.packet(2, struct.pack("<HH", frame, len(self.tiles)))
                writer.write(end)
                self.bytes_sent += len(end)
                self.frames += 1
                frame = frame % 0xFFFF + 1
                await writer.drain()
                now = loop.time()
                if next_due > now:
                    await asyncio.sleep(next_due - now)
                next_due = max(next_due + len(end) / self.rate, loop.time())
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass


class Rig:
    def __init__(self, folder, picture=False, close_first=False):
        self.folder = folder
        self.picture = picture
        self.radio = Radio(close_first=close_first)
        self.sink = Sink()
        self.picture_accepted = 0
        self.picture_bytes = 0
        self.picture_active = 0
        self.picture_rate = None
        self.picture_chunk = 65536
        self.picture_paused = False
        self.picture_resume = asyncio.Event()
        self.picture_event = asyncio.Event()
        self.picture_writers = []
        self.reserve: Any = None
        self.picture_server: Any = None
        self.usb_server: Any = None
        self.board: Any = None
        self.udp: Any = None

    async def handle_picture(self, reader, writer):
        self.picture_accepted += 1
        self.picture_active += 1
        self.picture_event.set()
        self.picture_writers.append(writer)
        try:
            while True:
                while self.picture_paused:
                    self.picture_resume.clear()
                    await self.picture_resume.wait()
                data = await reader.read(self.picture_chunk)
                if not data:
                    break
                self.picture_bytes += len(data)
                if self.picture_rate:
                    await asyncio.sleep(len(data) / self.picture_rate)
        except (ConnectionError, OSError):
            pass
        finally:
            self.picture_active -= 1

    async def start(self):
        loop = asyncio.get_running_loop()
        self.udp, _ = await loop.create_datagram_endpoint(lambda: self.sink, local_addr=("127.0.0.1", 0))
        telemetry_port = self.udp.get_extra_info("sockname")[1]
        if self.picture:
            self.picture_server = await asyncio.start_server(self.handle_picture, "127.0.0.1", 0)
            picture_port = self.picture_server.sockets[0].getsockname()[1]
        else:
            self.reserve = socket.socket()
            self.reserve.bind(("127.0.0.1", 0))
            picture_port = self.reserve.getsockname()[1]
        self.usb_server = await asyncio.start_server(self.radio.handle, "127.0.0.1", 0)
        usb_port = self.usb_server.sockets[0].getsockname()[1]
        env = {"SIM_USB": f"127.0.0.1:{usb_port}", "SIM_TELEMETRY_PORT": str(telemetry_port), "SIM_PICTURE_PORT": str(picture_port)}
        self.board = Board(self.folder, env)
        await self.board.start()

    async def stop(self):
        await self.board.stop()
        for writer in self.picture_writers:
            writer.close()
        await self.radio.stop()
        self.usb_server.close()
        if self.picture_server is not None:
            self.picture_server.close()
        try:
            async with asyncio.timeout(2):
                await self.usb_server.wait_closed()
                if self.picture_server is not None:
                    await self.picture_server.wait_closed()
        except TimeoutError:
            pass
        if self.reserve is not None:
            self.reserve.close()
        self.udp.close()


async def send_states(writer, armed=lambda: False, link=lambda: 0, every_s=0.2):
    try:
        while not writer.is_closing():
            writer.write(state(armed(), link()))
            await writer.drain()
            await asyncio.sleep(every_s)
    except (ConnectionError, OSError):
        pass


async def test_usb():
    folder = write_state("usb", NETS, ap="")
    accepted = 0
    tasks = []

    async def handle(reader, writer):
        nonlocal accepted
        accepted += 1
        if accepted == 1:
            writer.close()
            await writer.wait_closed()
            return
        tasks.append(asyncio.create_task(send_states(writer)))

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    board = Board(folder, {"SIM_USB": f"127.0.0.1:{port}"})
    try:
        await board.start()
        no_radio = await board.wait("no radio", 5)
        linking = await board.wait("disarmed, linking", 10)
        ok = bool(no_radio and linking and accepted >= 2)
        print(f"{'ok  ' if ok else 'FAIL'} usb: no radio={no_radio}, disarmed linking={linking}, connections={accepted}")
        return ok
    finally:
        await board.stop()
        server.close()
        await server.wait_closed()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_a(name, picture):
    folder = write_state(name, NETS, AP)
    rig = Rig(folder, picture=picture)
    try:
        await rig.start()
        if not await rig.board.wait("I net: address", 10):
            print(f"FAIL (a) {name}: no address")
            return False
        if picture and not await wait_until(rig.picture_event.is_set, 5):
            print(f"FAIL (a) {name}: picture not connected")
            return False
        frames = [gps_frame(i) for i in range(1, 6)]
        base = len(rig.sink.got)
        for frame in frames:
            await rig.radio.telemetry(frame)
        got = await wait_until(lambda: len(rig.sink.got) >= base + 5, 3)
        await asyncio.sleep(0.3)
        out = rig.sink.got[base:]
        extra = len(rig.sink.got) - base - 5
        tcp_ok = (not picture) or (rig.picture_accepted >= 1 and rig.picture_bytes == 0)
        ok = got and out == frames and extra == 0 and tcp_ok
        detail = f"picture={'listener' if picture else 'none'}"
        print(
            f"{'ok  ' if ok else 'FAIL'} (a) {name}: 5 GPS in, {len(out)} out, identical={out == frames}, "
            f"other={extra}, {detail}, tcp_bytes={rig.picture_bytes}"
        )
        return ok
    finally:
        await rig.stop()


async def start_flight(rig, name):
    if not await rig.board.wait("I net: address", 10):
        print(f"FAIL {name}: no address")
        return False
    pre = gps_frame(0)
    base = len(rig.sink.got)
    await rig.radio.telemetry(pre)
    if not await wait_until(lambda: len(rig.sink.got) >= base + 1, 2):
        print(f"FAIL {name}: preflight GPS not relayed")
        return False
    rig.radio.armed = True
    if not await rig.board.wait("I bridge: armed (", 2):
        print(f"FAIL {name}: did not arm")
        return False
    return True


async def gps_sender(rig, frames, stop):
    n = 0
    while not stop.is_set():
        n += 1
        frame = gps_frame(n)
        frames.append(frame)
        await rig.radio.telemetry(frame)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), 0.5)


async def test_b():
    folder = write_state("b", NETS, AP)
    rig = Rig(folder)
    try:
        await rig.start()
        if not await start_flight(rig, "(b)"):
            return False
        mark = rig.board.mark()
        start = asyncio.get_running_loop().time()
        frames = []
        base = len(rig.sink.got)
        for i in range(1, 61):
            frame = gps_frame(i)
            frames.append(frame)
            await rig.radio.telemetry(frame)
            await asyncio.sleep(max(0, start + i - asyncio.get_running_loop().time()))
        await asyncio.sleep(max(0, start + 60 - asyncio.get_running_loop().time()))
        await wait_until(lambda: len(rig.sink.got) >= base + 60, 3)
        out = rig.sink.got[base:]
        text = rig.board.text(mark)
        found = [word for word in ("scanning", "looking", "joining") if word in text]
        ok = out == frames and not found
        print(f"{'ok  ' if ok else 'FAIL'} (b) armed 60 s: 60 GPS in, {len(out)} out, identical={out == frames}, forbidden={found}")
        return ok
    finally:
        await rig.stop()


async def test_c():
    folder = write_state("c", NETS, AP)
    rig = Rig(folder)
    try:
        await rig.start()
        if not await rig.board.wait("I net: address", 10):
            print("FAIL (c): no address")
            return False
        base = len(rig.sink.got)
        mark = rig.board.mark()
        rig.radio.armed = True
        off = await rig.board.wait("Wi-Fi off", 3, since=mark)
        for i in range(1, 11):
            await rig.radio.telemetry(attitude_frame(i))
            await asyncio.sleep(0.2)
        await asyncio.sleep(0.3)
        out = len(rig.sink.got) - base
        ok = off and out == 0
        print(f"{'ok  ' if ok else 'FAIL'} (c) armed attitude only: Wi-Fi off={off}, datagrams={out}")
        return ok
    finally:
        await rig.stop()


async def test_d():
    folder = write_state("d", NETS, AP)
    rig = Rig(folder)
    frames = []
    stop = asyncio.Event()
    sender = None
    try:
        await rig.start()
        if not await start_flight(rig, "(d)"):
            return False
        mark = rig.board.mark()
        base = len(rig.sink.got)
        sender = asyncio.create_task(gps_sender(rig, frames, stop))
        if not await wait_until(lambda: len(rig.sink.got) > base, 2):
            print("FAIL (d): no datagram in flight")
            return False
        gone = asyncio.get_running_loop().time()
        write_ap(folder, "")
        lost = await rig.board.wait("I net: left: lost", 8, since=mark)
        await asyncio.sleep(max(0, gone + 8 - asyncio.get_running_loop().time()))
        settled = len(rig.sink.got)
        write_ap(folder, AP)
        back = asyncio.get_running_loop().time()
        resumed = await wait_until(lambda: len(rig.sink.got) > settled, 20)
        elapsed = asyncio.get_running_loop().time() - back
        text = rig.board.text(mark)
        scans = text.count("scanning") + text.count("looking for")
        ok = lost and resumed and elapsed <= 20 and scans == 0
        print(
            f"{'ok  ' if ok else 'FAIL'} (d) hotspot gone 8 s in flight: lost={lost}, "
            f"datagram back after {elapsed:.2f} s, scans_or_looks={scans}"
        )
        return ok
    finally:
        stop.set()
        if sender is not None:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        await rig.stop()


async def test_e():
    folder = write_state("e", NETS, AP)
    rig = Rig(folder)
    frames = []
    stop = asyncio.Event()
    sender = None
    try:
        await rig.start()
        if not await start_flight(rig, "(e)"):
            return False
        mark = rig.board.mark()
        base = len(rig.sink.got)
        sender = asyncio.create_task(gps_sender(rig, frames, stop))
        if not await wait_until(lambda: len(rig.sink.got) > base, 2):
            print("FAIL (e): no datagram in flight")
            return False
        paused = asyncio.get_running_loop().time()
        rig.radio.paused = True
        off = await rig.board.wait("Wi-Fi off", 2, since=mark)
        await asyncio.sleep(max(0, paused + 2 - asyncio.get_running_loop().time()))
        held = asyncio.get_running_loop().time() - paused
        settled = len(rig.sink.got)
        resume = rig.board.mark()
        rig.radio.paused = False
        wanted = await rig.board.wait("Wi-Fi wanted", 8, since=resume)
        back = await rig.board.wait("I net: address", 8, since=resume)
        resumed = await wait_until(lambda: len(rig.sink.got) > settled, 8)
        ok = off and wanted and back and resumed
        print(
            f"{'ok  ' if ok else 'FAIL'} (e) no STATE for {held:.1f} s in flight: Wi-Fi off={off}, "
            f"Wi-Fi wanted={wanted}, address={back}, datagrams={resumed}"
        )
        return ok
    finally:
        stop.set()
        if sender is not None:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        await rig.stop()


def summarize(times):
    if not times:
        return "median=-- ms, 95%=-- ms, longest=-- ms"
    rows = sorted(times)
    mid = len(rows) // 2
    median = rows[mid] if len(rows) % 2 else (rows[mid - 1] + rows[mid]) / 2
    p95 = rows[max(0, math.ceil(0.95 * len(rows)) - 1)]
    return f"median={median * 1000:.1f} ms, 95%={p95 * 1000:.1f} ms, longest={rows[-1] * 1000:.1f} ms"


async def pause_picture(rig, at, duration):
    loop = asyncio.get_running_loop()
    await asyncio.sleep(max(0, at - loop.time()))
    rig.picture_paused = True
    await asyncio.sleep(duration)
    rig.picture_paused = False
    rig.picture_resume.set()


async def busy_run(rig, screen, frames=600, every=0.02, pause_at=None, pause_s=3.0):
    loop = asyncio.get_running_loop()
    base = len(rig.sink.got)
    bytes0 = screen.bytes_sent
    sent_at = {}
    sent_frames = []
    t0 = loop.time()
    pauser = asyncio.create_task(pause_picture(rig, t0 + pause_at, pause_s)) if pause_at is not None else None
    for i in range(1, frames + 1):
        await asyncio.sleep(max(0, t0 + (i - 1) * every - loop.time()))
        frame = gps_frame(1000 + i)
        sent_frames.append(frame)
        sent_at[i] = loop.time()
        await rig.radio.telemetry(frame)
    await wait_until(lambda: len(rig.sink.got) - base >= frames, 10)
    end = loop.time()
    if pauser is not None:
        await asyncio.gather(pauser, return_exceptions=True)
    index = {frame: i for i, frame in enumerate(sent_frames, 1)}
    times = rig.sink.times[base:]
    data = rig.sink.got[base:]
    seen = set()
    latencies = []
    other = 0
    for stamp, packet in zip(times, data, strict=True):
        idx = index.get(packet)
        if idx is None:
            other += 1
            continue
        seen.add(idx)
        latencies.append(stamp - sent_at[idx])
    rate = (screen.bytes_sent - bytes0) / max(0.001, end - t0)
    return latencies, frames - len(seen), other, rate, end - t0


async def test_busy_disarmed(name, picture_rate=None, pause_at=None):
    folder = write_state(name, NETS, AP)
    rig = Rig(folder, picture=True)
    rig.picture_rate = picture_rate
    rig.picture_chunk = 2048 if picture_rate else 65536
    screen = ScreenStream(rig.radio)
    try:
        await rig.start()
        rig.radio.on_data = screen.feed
        if not await rig.board.wait("I net: address", 10):
            print(f"FAIL {name}: no address")
            return False
        if not await wait_until(lambda: rig.picture_bytes >= 4096, 10):
            print(f"FAIL {name}: picture not flowing")
            return False
        latencies, lost, other, rate, elapsed = await busy_run(rig, screen, pause_at=pause_at)
        ok = lost == 0 and other == 0
        print(
            f"{'ok  ' if ok else 'FAIL'} {name}: 600 frames in {elapsed:.1f} s, {summarize(latencies)}, lost={lost}, other={other}, "
            f"screen={rate / 1e6:.2f} MB/s"
        )
        return ok
    finally:
        screen.stop()
        await rig.stop()


async def test_busy_armed(name):
    folder = write_state(name, NETS, AP)
    rig = Rig(folder, picture=True)
    screen = ScreenStream(rig.radio)
    try:
        await rig.start()
        rig.radio.on_data = screen.feed
        if not await rig.board.wait("I net: address", 10):
            print(f"FAIL {name}: no address")
            return False
        if not await wait_until(lambda: rig.picture_bytes >= 4096, 10):
            print(f"FAIL {name}: picture not flowing")
            return False
        base = len(rig.sink.got)
        await rig.radio.telemetry(gps_frame(0))
        if not await wait_until(lambda: len(rig.sink.got) >= base + 1, 2):
            print(f"FAIL {name}: preflight GPS not relayed")
            return False
        rig.radio.armed = True
        if not await rig.board.wait("I bridge: armed (", 2):
            print(f"FAIL {name}: did not arm")
            return False
        await wait_until(lambda: rig.picture_active == 0, 2)
        await asyncio.sleep(0.2)
        bytes_mark, accepted_mark = rig.picture_bytes, rig.picture_accepted
        latencies, lost, other, rate, elapsed = await busy_run(rig, screen)
        quiet_picture = rig.picture_bytes == bytes_mark and rig.picture_accepted == accepted_mark
        ok = lost == 0 and other == 0 and quiet_picture
        print(
            f"{'ok  ' if ok else 'FAIL'} {name}: 600 frames in {elapsed:.1f} s, {summarize(latencies)}, lost={lost}, "
            f"other={other}, screen={rate / 1e6:.2f} MB/s, picture_bytes_after_arm={rig.picture_bytes - bytes_mark}, "
            f"connections_after_arm={rig.picture_accepted - accepted_mark}"
        )
        return ok
    finally:
        screen.stop()
        await rig.stop()


async def test_reset():
    """A board killed in flight is a reset (RTC note kept, SIM_REASON panic): back on the hotspot with no scan."""
    folder = write_state("reset", NETS, AP)
    rig = Rig(folder)
    ok = True
    frames, stop = [], asyncio.Event()
    sender = None
    try:
        await rig.start()
        if not await start_flight(rig, "(reset)"):
            return False
        sender = asyncio.create_task(gps_sender(rig, frames, stop))
        base = len(rig.sink.got)
        if not await wait_until(lambda: len(rig.sink.got) > base, 3):
            print("FAIL reset: no telemetry before the crash")
            return False
        await asyncio.sleep(0.3)  # let the firmware flush its RTC note after it is met
        for delay in (1, 3, 10):
            env = dict(rig.board.env)
            env["SIM_REASON"] = "4"  # ESP_RST_PANIC
            await rig.board.stop()
            await asyncio.sleep(delay)
            board = Board(folder, env)
            await board.start()
            rig.board = board
            settled = len(rig.sink.got)
            started = asyncio.get_running_loop().time()
            resumed = await wait_until(lambda level=settled: len(rig.sink.got) > level, 15)
            elapsed = asyncio.get_running_loop().time() - started
            text = board.text(0)
            scans = text.count("scanning") + text.count("looking for")
            good = resumed and scans == 0 and "I bridge: armed" in text and "I net: joining" in text
            ok &= good
            print(
                f"{'ok  ' if good else 'FAIL'} reset in flight, killed {delay} s: positions back in {elapsed:.2f} s, "
                f"resumed={resumed}, scans={scans}"
            )
    finally:
        stop.set()
        if sender is not None:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        await rig.stop()

    # First power-on while armed: RTC noise is not the note, so it stays off the air.
    folder = write_state("reset-armed", NETS, AP)
    rig = Rig(folder)
    sender = None
    try:
        await rig.start()
        rig.radio.armed = True
        stop = asyncio.Event()
        sender = asyncio.create_task(gps_sender(rig, [], stop))
        await asyncio.sleep(4.0)
        text = rig.board.text(0)
        off = "I net: address" not in text and "I net: radio on" not in text
        ok &= off
        print(f"{'ok  ' if off else 'FAIL'} reset first power-on armed: stays off: {off}")
    finally:
        stop.set()
        if sender is not None:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        await rig.stop()

    # Crash with an analog drone (armed, no GPS): the note was met, but there is nothing to fly with; off.
    folder = write_state("reset-analog", NETS, AP)
    rig = Rig(folder)
    try:
        await rig.start()
        if not await rig.board.wait("I net: address", 10):
            print("FAIL reset analog: no address before the crash")
            return False
        rig.radio.armed = True
        await asyncio.sleep(0.5)
        env = dict(rig.board.env)
        env["SIM_REASON"] = "9"  # ESP_RST_BROWNOUT
        await rig.board.stop()
        await asyncio.sleep(1.0)
        board = Board(folder, env)
        await board.start()
        rig.board = board
        mark = board.mark()
        await asyncio.sleep(5.0)
        text = board.text(mark)
        off = "I net: address" not in text and "I net: radio on" not in text
        ok &= off
        print(f"{'ok  ' if off else 'FAIL'} reset with analog drone: Wi-Fi stays off: {off}")
    finally:
        await rig.stop()
    return ok


async def main():
    if not FW.exists():
        raise SystemExit(f"no {FW}: run ./tgemu setup board")
    results = [
        await test_usb(),
        await test_a("a-none", False),
        await test_a("a-listener", True),
        await test_b(),
        await test_c(),
        await test_d(),
        await test_e(),
        await test_reset(),
        await test_busy_disarmed("f", None, None),
        await test_busy_disarmed("g-slow", 50_000, None),
        await test_busy_disarmed("g-stop", None, 3.0),
        await test_busy_armed("h"),
    ]
    print("all good" if all(results) else "FAILED")
    return 0 if all(results) else 1


if __name__ == "__main__":
    isolate()
    raise SystemExit(asyncio.run(main()))
