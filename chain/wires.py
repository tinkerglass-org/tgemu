# SPDX-License-Identifier: AGPL-3.0-or-later
"""All the links between the parts, in one process, and the only writer of the log.

Every link runs through here, so each frame gets its line at the same clock whether real code or a stand-in sent it, and
cutting, losing and delaying work the same everywhere.
"""

import asyncio
import collections
import contextlib
import json
import math
import pathlib
import random
import struct
import sys
import time
from typing import Any

from chain import crsf
from chain.part import HOST, Part, dial, udp
from chain.stalls import Stalls

part = Part()
start = part.set["start"]
log = open(f"{part.folder}/log.jsonl", "a", buffering=1)
# A board scenario's bridge carries the telemetry; the module's own Wi-Fi is not in that chain.
try:
    config = json.loads((pathlib.Path(part.folder) / "run.json").read_text())
except OSError:
    config = {"parts": {}}
BOARD = "board" in config.get("parts", {})


def write(**line):
    log.write(json.dumps({"t": round(time.monotonic() - start, 5), **line}, separators=(",", ":")) + "\n")


class Hop:
    """One link. `down` is the way from the drone to the goggles."""

    def __init__(self, name):
        self.name = name
        self.on, self.loss, self.delay = True, 0.0, 0.0
        self.sticks = {"": 0, "lost": 0}

    def set(self, new):
        self.on = new.get("on", self.on)
        self.loss = new.get("loss", self.loss)
        self.delay = new.get("delay", self.delay)

    def fate(self, there):
        if not self.on:
            return "cut"
        if not there:
            return "nobody"
        return "loss" if random.random() < self.loss else ""

    def pass_on(self, way, kind, frame, data, send, extra=None):
        """Logs one frame and sends `data`, what carried it. Sticks come 500 times a second: only counted."""
        drop = self.fate(send)
        if kind == "sticks":
            self.sticks["lost" if drop else ""] += 1
        else:
            fields = dict(extra or {})
            if frame and frame[2] == crsf.LINK:
                fields.update(zip(("up", "down", "rssi"), crsf.link_quality(frame), strict=True))
            if self.name == "wifi" and not drop:
                fields["data"] = data.hex()  # what the goggles got, to find out later what they made of it
            write(hop=self.name, way=way, type=kind, hash=crsf.digest(frame or data), len=len(frame or data), drop=drop, **fields)
        if drop:
            return
        if self.delay:
            asyncio.get_running_loop().call_later(self.delay, send, data)
        else:
            send(data)

    def count_sticks(self):
        passed, lost = self.sticks.values()
        if passed or lost:
            write(hop=self.name, way="up", type="sticks", n=passed, lost=lost)
        self.sticks = {"": 0, "lost": 0}


def name_of(frame):
    return crsf.NAMES.get(frame[2], f"0x{frame[2]:02x}")


def usb_extra(kind, payload):
    if kind == crsf.STATE and len(payload) == 4:
        ch5, link, battery = struct.unpack("<hBB", payload)
        return {"ch5": ch5, "link": link, "battery": battery}
    if kind == 2 and len(payload) == 4:
        frame, tiles = struct.unpack("<HH", payload)
        return {"frame": frame, "tiles": tiles}
    return None


class Serial(Hop):
    """Two ends that come and go. The part nearer to the drone listens and is dialled, the other one calls us."""

    ways = {"dialled": "down", "caller": "up"}

    def __init__(self, name, usb=False):
        super().__init__(name)
        self.usb = usb
        self.ends = {}

    async def run(self):
        server = await asyncio.start_server(self.called, HOST, part.ports[self.name + "_in"])
        while server:
            await self.serve("dialled", *await dial(part.ports[self.name]))

    async def called(self, reader, writer):
        await self.serve("caller", reader, writer)

    async def serve(self, end, reader, writer):
        self.ends[end] = writer
        buffer = bytearray()
        try:
            while data := await reader.read(4096):
                buffer += data
                self.take(end, buffer)
        except OSError:
            pass
        if self.ends.get(end) is writer:
            del self.ends[end]
            if self.usb:
                other = self.ends.pop("caller" if end == "dialled" else "dialled", None)
                if other is not None:
                    other.close()
        writer.close()

    def take(self, end, buffer):
        way = self.ways[end]
        other = self.ends.get("caller" if end == "dialled" else "dialled")
        send = other and (lambda data: other.is_closing() or other.write(data))
        if not self.usb:
            for frame in crsf.frames(buffer):
                self.pass_on(way, name_of(frame), frame, frame, send)
            return
        # The USB console is bytes as well: "screen\n" and "q" go between the board and the radio
        # beside the E S packets and must reach the radio.
        while buffer:
            if buffer[:2] == b"ES":
                if len(buffer) < 5:
                    return
                size = 7 + int.from_bytes(buffer[3:5], "little")
                if len(buffer) < size:
                    return
                packet = bytes(buffer[:size])
                if crsf.crc16(packet[2:-2]) != int.from_bytes(packet[-2:], "little"):
                    raw = bytes(buffer[:1])
                    del buffer[:1]
                    if send:
                        send(raw)
                    continue
                del buffer[:size]
                kind, payload = packet[2], packet[5:-2]
                if kind == crsf.TELEMETRY and crsf.is_frame(payload):
                    self.pass_on(way, name_of(payload), payload, packet, send)
                else:
                    self.pass_on(way, f"packet {kind}", None, packet, send, usb_extra(kind, payload))
                continue
            at = buffer.find(b"ES", 1)
            if at < 0:
                cut = len(buffer) - 1 if buffer.endswith(b"E") else len(buffer)
                if cut > 0:
                    raw = bytes(buffer[:cut])
                    del buffer[:cut]
                    if send:
                        send(raw)
                return
            raw = bytes(buffer[:at])
            del buffer[:at]
            if send:
                send(raw)


class Bay(Serial):
    """Between the ELRS transmitter and the radio. The transmitter's own Wi-Fi backpack sends the drone's frames to the goggles as well."""

    def pass_on(self, way, kind, frame, data, send, extra=None):
        super().pass_on(way, kind, frame, data, send, extra)
        if not BOARD and way == "down" and frame[2] in crsf.FROM_DRONE:
            wifi.take_udp(frame)


class Air(Hop):
    """Datagrams of one CRSF frame each."""

    def __init__(self, name, ways):
        super().__init__(name)
        self.pairs = ways

    async def run(self):
        out = await udp()
        for way, source, target in self.pairs:
            await udp(self.taker(way, lambda data, to=target: out.sendto(data, (HOST, part.ports[to]))), part.ports[source])

    def taker(self, way, send):
        def take(data):
            if crsf.is_frame(data):
                self.pass_on(way, name_of(data), data, data, send)

        return take


# 2.4 GHz 802.11n HT20 and 802.11b rates by RSSI: a common 2.4 GHz chip (ESP32-S3), its datasheet v2.2 Table 6-4
# (receiver sensitivity at 8 % PER for 11b, 10 % PER for 11g/n) and ESP-IDF 5.5.4
# esp_wifi_types_generic.h:983-1004. Thresholds in dBm, rates in Mbit/s, nDBPS for 800 ns GI.
PHY_RATES = (
    (-98.4, 1.0, None, "b", "11b 1M"),
    (-95.4, 2.0, None, "b", "11b 2M"),
    (-93.0, 5.5, None, "b", "11b 5.5M"),
    (-92.6, 6.5, 26, "n", "HT20 MCS0"),
    (-91.0, 13.0, 52, "n", "HT20 MCS1"),
    (-88.6, 11.0, None, "b", "11b 11M"),
    (-88.2, 19.5, 78, "n", "HT20 MCS2"),
    (-85.0, 26.0, 104, "n", "HT20 MCS3"),
    (-81.8, 39.0, 156, "n", "HT20 MCS4"),
    (-77.4, 52.0, 208, "n", "HT20 MCS5"),
    (-75.8, 58.5, 234, "n", "HT20 MCS6"),
    (-74.2, 65.0, 260, "n", "HT20 MCS7"),
)
SLOT_N, SIFS_N, DIFS_N, PREAMBLE_N, ACK_N = 9e-6, 10e-6, 28e-6, 36e-6, 44e-6
SLOT_B, SIFS_B, DIFS_B, PREAMBLE_B, ACK_B = 20e-6, 10e-6, 50e-6, 192e-6, 304e-6
MAC_FCS, LLC_IP, UDP_H, TCP_H = 28, 28, 8, 20
RETRY_LIMIT = 7
CW_MIN, CW_MAX = 15, 1023
BUSY_FRAME_S = 1e-3  # typical other-BSS burst to wait behind (guess)
TCP_RTO = 1.0
CATCH_UP_S = 0.5  # a send this far behind the clock still counts from when it was due
LEN_LOSS_LENGTHS = (32, 200, 600, 1400)  # bytes
WIFI_SETTINGS = ("wifi_signal", "wifi_busy", "wifi_bursts", "wifi_len_loss", "wifi_stalls", "wifi_stall_at", "wifi_seed")


def phy_for(signal):
    """The fastest rate whose RX-sensitivity threshold the signal meets."""
    best = None
    for threshold, rate, ndbps, mode, label in PHY_RATES:
        if signal >= threshold and (best is None or rate > best[1]):
            best = (threshold, rate, ndbps, mode, label)
    if best is None:
        threshold, rate, ndbps, mode, label = PHY_RATES[0]
        best = (threshold, rate, ndbps, mode, label)
    return best


async def read_since(reader, size, was):
    """What there is to read, and since when: `was`, the end of the last send, if it was waiting already."""
    loop = asyncio.get_running_loop()
    asked = loop.time()
    data = await reader.read(size)
    now = loop.time()
    return data, was if now - asked < 1e-3 else now


class Wifi(Hop):
    """Telemetry (UDP) and a viewer of Screen Cast (TCP) over one modelled 2.4 GHz channel. Without a wifi_* setting it is a perfect wire.

    Settings: wifi_signal (dBm),
    wifi_busy (percent of airtime another BSS takes), wifi_bursts ([per second, ms]: what is sent meanwhile is destroyed),
    wifi_stalls ("calm", "bad" or [per minute, median ms, spread]: what is sent meanwhile waits; chain/stalls.py),
    wifi_stall_at ([seconds since the start, ms]: one more) and wifi_seed (another one, other stalls).
    """

    def __init__(self):
        super().__init__("wifi")
        self.udp_out: Any = None
        self.model_on = False
        self.signal, self.busy, self.burst_rate, self.burst_ms = -50.0, 0.0, 0.0, 0.0
        self.len_loss = (0.0, 0.0, 0.0, 0.0)
        self.air_free = 0.0
        self.stalls = Stalls(None)
        self.held = {"there": 0.0, "back": 0.0}  # until when a stall keeps each way; the other can use the air
        self.bursts = collections.deque()
        self.next_burst = None
        self.cast_segments, self.cast_retries, self.cast_bytes = 0, 0, 0
        self.configure()

    def configure(self):
        self.model_on = any(part.set.get(key) is not None for key in WIFI_SETTINGS if key != "wifi_seed")
        signal = part.set.get("wifi_signal")
        busy = part.set.get("wifi_busy")
        bursts = part.set.get("wifi_bursts")
        length_loss = part.set.get("wifi_len_loss")
        if length_loss is None:
            self.len_loss = (0.0, 0.0, 0.0, 0.0)
        else:
            if isinstance(length_loss, str):
                length_loss = length_loss.replace("/", ",").split(",")
            loss = tuple(float(v) / 100.0 for v in length_loss)
            if len(loss) != len(LEN_LOSS_LENGTHS):
                raise ValueError(f"wifi_len_loss wants {len(LEN_LOSS_LENGTHS)} percentages at {LEN_LOSS_LENGTHS}")
            self.len_loss = tuple(max(0.0, min(1.0, v)) for v in loss)
        self.signal = float(-50 if signal is None else signal)
        self.busy = max(0.0, min(95.0, float(0 if busy is None else busy)))
        bursts = (0.0, 0.0) if bursts is None else bursts
        if isinstance(bursts, str):
            rates = bursts.replace("/", ",").split(",")
            bursts = (float(rates[0]), float(rates[1])) if len(rates) >= 2 else (float(rates[0]), 100.0)
        self.burst_rate, self.burst_ms = float(bursts[0]), float(bursts[1])
        if not self.burst_rate or not self.burst_ms:
            self.burst_rate = self.burst_ms = 0.0
            self.bursts.clear()
            self.next_burst = None
        if not self.model_on:
            self.bursts.clear()
        self.configure_stalls()

    def configure_stalls(self):
        once = part.set.get("wifi_stall_at")
        if isinstance(once, str):
            once = [float(one) for one in once.replace("/", ",").split(",")]
        at = [(start + once[0], once[1])] if once else []
        self.stalls = Stalls(part.set.get("wifi_stalls"), part.set.get("wifi_seed", 1), start, at)

    def set(self, new):
        super().set(new)
        if any(key in new for key in WIFI_SETTINGS):
            self.configure()

    def rate(self):
        return phy_for(self.signal)

    def length_loss(self, size):
        """Per-attempt loss against packet length: percentages at 32, 200, 600, 1400 bytes, linear between."""
        p = self.len_loss
        if not any(p):
            return 0.0
        if size <= LEN_LOSS_LENGTHS[0]:
            return p[0]
        for i in range(1, len(p)):
            if size <= LEN_LOSS_LENGTHS[i]:
                a, b = LEN_LOSS_LENGTHS[i - 1], LEN_LOSS_LENGTHS[i]
                return p[i - 1] + (p[i] - p[i - 1]) * (size - a) / (b - a)
        return p[-1]

    def per(self, threshold, mode, size=0):
        """Per-attempt loss: datasheet PER at threshold, 10x better per 3 dB above it (guess), plus length."""
        base = 0.08 if mode == "b" else 0.10
        loss = base * 10 ** (-(self.signal - threshold) / 3.0)
        phy = min(0.95, max(0.001, loss) + 0.02 * self.busy / 100.0 + self.loss)
        return 1.0 - (1.0 - phy) * (1.0 - self.length_loss(size))

    def airtime(self, size, kind, broadcast=False, cw=CW_MIN):
        """One transmission attempt plus its IFS, backoff and ACK (seconds)."""
        if broadcast:
            rate, mode, ndbps, slot, difs, sifs = 1.0, "b", None, SLOT_B, DIFS_B, 0.0
            extra, ack = 0.0, 0.0
        else:
            _threshold, rate, ndbps, mode, _label = self.rate()
            if mode == "n":
                slot, difs, sifs, extra, ack = SLOT_N, DIFS_N, SIFS_N, PREAMBLE_N, ACK_N
            else:
                slot, difs, sifs, extra, ack = SLOT_B, DIFS_B, SIFS_B, PREAMBLE_B, ACK_B
        frame = MAC_FCS + LLC_IP + size + (UDP_H if kind == "udp" else TCP_H)
        data = extra + math.ceil((16 + 8 * frame + 6) / ndbps) * 4e-6 if mode == "n" else extra + frame * 8 / (rate * 1e6)
        slots = 0 if broadcast else random.randrange(cw + 1)
        return difs + slots * slot + data + sifs + ack

    def _bursts(self, end):
        if not self.burst_rate or not self.burst_ms:
            return
        now = asyncio.get_running_loop().time()
        if self.next_burst is None:
            self.next_burst = now + random.expovariate(self.burst_rate)
        while self.next_burst <= end:
            self.bursts.append((self.next_burst, self.next_burst + self.burst_ms / 1000.0))
            self.next_burst += random.expovariate(self.burst_rate)
        while self.bursts and self.bursts[0][1] < now - 1.0:
            self.bursts.popleft()

    def _in_burst(self, start, end):
        self._bursts(end)
        return any(start < be and end > bs for bs, be in self.bursts)

    def reserve(self, size, kind, broadcast=False, since=None, way="there"):
        """Plays the attempts for one frame; returns (delivered_at or None, finished_at, dropped).

        `since`: when a sender that was waiting for the air had it ready. This process wakes up milliseconds late, more on a
        busy computer, and a frame takes less than one: counted from now, that would be the channel's rate.
        """
        now = asyncio.get_running_loop().time()
        ready = max(now if since is None else min(now, max(since, now - CATCH_UP_S)), self.air_free)
        start = self.stalls.end(way, max(ready, self.held[way]))
        stalled = start > ready
        share = self.busy / 100.0
        if share and random.random() < share:
            start += random.uniform(0, BUSY_FRAME_S)
        threshold, _rate, _ndbps, mode, _label = self.rate()
        loss = 0.0 if broadcast else self.per(threshold, mode, size)
        attempts = 1 if broadcast else RETRY_LIMIT
        cw, t, failed = CW_MIN, start, True
        for _ in range(attempts):
            air = self.airtime(size, kind, broadcast, cw)
            if share:
                air /= 1.0 - share
            end = t + air
            failed = random.random() < loss or self._in_burst(t, end)
            t = end
            if not failed:
                break
            cw = min(CW_MAX, cw * 2 + 1)
        if stalled:
            self.held[way] = t
        else:
            self.air_free = t
        return None if failed else t, t, failed

    def log_frame(self, kind, frame, data, drop="", extra=None):
        fields = dict(extra or {})
        if frame and frame[2] == crsf.LINK:
            fields.update(zip(("up", "down", "rssi"), crsf.link_quality(frame), strict=True))
        write(hop=self.name, way="down", type=kind, hash=crsf.digest(frame or data), len=len(frame or data), drop=drop, **fields)

    def arrive(self, data):
        self.udp_out.sendto(data, (HOST, part.ports["wifi"]))

    def deliver_udp(self, kind, data, extra):
        self.log_frame(kind, data, data, "", extra)
        self.arrive(data)

    def drop_udp(self, kind, data, extra, why):
        self.log_frame(kind, data, data, why, extra)

    async def run(self):
        self.udp_out = await udp()
        self.board_in = await udp(self.take_udp, part.ports["wifi_in"])
        if part.set.get("cast_port"):
            await asyncio.start_server(self.cast_client, HOST, part.ports["cast"])
            self.cast_report_task = asyncio.create_task(self.cast_report())
        await asyncio.Event().wait()

    def take_udp(self, data):
        if not crsf.is_frame(data):
            return
        kind = name_of(data)
        if not self.model_on:
            self.pass_on("down", kind, data, data, self.arrive)
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        if not self.on:
            self.drop_udp(kind, data, None, "cut")
            return
        deliver_at, end_at, dropped = self.reserve(len(data), "udp")
        if dropped:
            loop.call_later(max(0.0, end_at - now), self.drop_udp, kind, data, None, "loss")
        else:
            loop.call_later(max(0.0, deliver_at - now), self.deliver_udp, kind, data, None)

    async def cast_send(self, data, writer, since, way="back"):
        """TCP bytes of a Screen Cast viewer over the same channel, split at 1460 bytes like TCP segments.

        They were there at `since`; returns when the air was free again, None when it is over."""
        loop = asyncio.get_running_loop()
        if self.model_on and not self.on:
            return None
        for start in range(0, len(data), 1460):
            segment = data[start : start + 1460]
            while not writer.is_closing():
                if not self.model_on:
                    deliver = end = loop.time()
                    dropped = False
                else:
                    deliver, end, dropped = self.reserve(len(segment), "tcp", since=since, way=way)
                if not dropped:
                    self.cast_segments += 1
                    self.cast_bytes += len(segment)
                    if deliver > loop.time():
                        await asyncio.sleep(deliver - loop.time())
                    if writer.is_closing():
                        return None
                    writer.write(segment)
                    await writer.drain()
                    since = end
                    break
                self.cast_retries += 1
                since = end + TCP_RTO
                await asyncio.sleep(max(0.0, since - loop.time()))
        return since

    async def cast_report(self):
        while True:
            await asyncio.sleep(5)
            if self.cast_segments:
                write(ev="cast_model", segments=self.cast_segments, retries=self.cast_retries, bytes=self.cast_bytes)

    async def cast_client(self, reader, writer):
        """A TCP proxy for the Screen Cast bridge's PC viewer (set cast_port names the bridge's port)."""
        if self.model_on and not self.on:
            writer.close()
            return
        try:
            target_port = int(part.set["cast_port"])
            up_reader, up_writer = await asyncio.open_connection(HOST, target_port)
        except (OSError, ValueError):
            writer.close()
            return

        async def side(src, dst, way):
            since = 0.0
            try:
                while True:
                    data, since = await read_since(src, 4096, since)
                    if not data or (since := await self.cast_send(data, dst, since, way)) is None:
                        break
            except (ConnectionError, OSError):
                pass
            finally:
                with contextlib.suppress(Exception):
                    dst.close()

        both = [asyncio.create_task(side(reader, up_writer, "there")), asyncio.create_task(side(up_reader, writer, "back"))]
        _, pending = await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*both, return_exceptions=True)


wifi = Wifi()
hops = [Serial("uart"), Bay("bay"), Serial("usb", usb=True), wifi]
if "air_down" in part.ports:
    hops.append(Air("air", [("down", "air_down", "air_module"), ("up", "air_up", "air_receiver")]))
by_name = {hop.name: hop for hop in hops}


def control(line):
    """{"hop": NAME, "on"/"loss"/"delay": ...} changes a link; everything else is only noted in the log."""
    write(**line)
    event = line.get("ev")
    if event == "set" and line.get("hop") in by_name:
        by_name[line["hop"]].set(line)
    elif event == "set" and any(str(key).startswith("wifi_") for key in line):
        wifi.configure()


async def main():
    truth = await udp(lambda data: write(ev="truth", **json.loads(data)), part.ports["truth"])
    tasks = [asyncio.create_task(hop.run()) for hop in hops]
    await asyncio.sleep(0)
    part.say(ready=True)
    while not truth.is_closing():
        await asyncio.sleep(0.25)
        for hop in hops:
            hop.count_sticks()
        for task in tasks:
            if task.done():
                task.result()


part.changed = control
if __name__ == "__main__":
    try:
        part.run(main)
    except KeyboardInterrupt:
        sys.exit(0)
