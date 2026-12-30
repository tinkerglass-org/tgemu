# SPDX-License-Identifier: AGPL-3.0-or-later
"""CRSF frames, and the packets of the radio's USB port that carry them."""

import hashlib
import struct

GPS, VARIO, BATTERY, BARO_ALT, HEARTBEAT, BARO = 0x02, 0x07, 0x08, 0x09, 0x0B, 0x11
LINK, RC, ATTITUDE, MODE, GPS_TIME, HANDSET = 0x14, 0x16, 0x1E, 0x21, 0x03, 0x3A
PING, DEVICE, ENTRY, READ, WRITE, STATUS, COMMAND = 0x28, 0x29, 0x2B, 0x2C, 0x2D, 0x2E, 0x32
# What the flight controller makes. The rest starts in the module or the radio.
FROM_DRONE = {GPS, VARIO, BATTERY, BARO_ALT, BARO, ATTITUDE, MODE, GPS_TIME}
NAMES = {
    GPS: "position",
    ATTITUDE: "attitude",
    MODE: "mode",
    BATTERY: "battery",
    BARO_ALT: "height",
    VARIO: "climb",
    BARO: "pressure",
    GPS_TIME: "gps time",
    LINK: "link",
    HANDSET: "timing",
    HEARTBEAT: "heartbeat",
    RC: "sticks",
}
ADDRESSES = {0xC8, 0xEA, 0xEC, 0xEE}
STATE, TELEMETRY = 3, 7  # packet types on USB, screen_stream.h


def _crc8_table(polynomial):
    table = []
    for n in range(256):
        for _ in range(8):
            n = (n << 1 ^ polynomial if n & 0x80 else n << 1) & 0xFF
        table.append(n)
    return bytes(table)


CRC8, CRC8_COMMAND = _crc8_table(0xD5), _crc8_table(0xBA)


def crc8(data, table=CRC8):
    c = 0
    for b in data:
        c = table[c ^ b]
    return c


def crc16(data):
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = (c << 1 ^ 0x1021 if c & 0x8000 else c << 1) & 0xFFFF
    return c


def frame(kind, payload, address=0xC8):
    body = bytes([kind]) + payload
    return bytes([address, len(body) + 1]) + body + bytes([crc8(body)])


def is_frame(data):
    return 5 <= len(data) <= 64 and data[1] + 2 == len(data) and crc8(data[2:-1]) == data[-1]


def digest(data):
    """Names a frame on every hop. Without the address: ELRS writes its own there."""
    return hashlib.blake2b(data[2:-1], digest_size=5).hexdigest()


def frames(buffer):
    """Takes whole frames out of a bytearray that a serial port fills."""
    while len(buffer) >= 4:
        size = buffer[1] + 2
        if buffer[0] not in ADDRESSES or not 4 <= size <= 64:
            del buffer[0]
            continue
        if len(buffer) < size:
            return
        if crc8(buffer[2 : size - 1]) != buffer[size - 1]:
            del buffer[0]
            continue
        yield bytes(buffer[:size])
        del buffer[:size]


def packet(kind, payload):
    body = struct.pack("<BH", kind, len(payload)) + payload
    return b"ES" + body + struct.pack("<H", crc16(body))


def packets(buffer):
    """Takes whole "E S" packets out of a bytearray: (type, payload, the packet itself)."""
    while len(buffer) >= 7:
        if buffer[:2] != b"ES":
            del buffer[0]
            continue
        size = 7 + int.from_bytes(buffer[3:5], "little")
        if len(buffer) < size:
            return
        if crc16(buffer[2 : size - 2]) != int.from_bytes(buffer[size - 2 : size], "little"):
            del buffer[0]
            continue
        yield buffer[2], bytes(buffer[5 : size - 2]), bytes(buffer[:size])
        del buffer[:size]


def model_id(number):
    """What EdgeTX tells a module that came alive (crossfire.cpp); an ELRS module waits for it before it sends."""
    body = bytes([0xEE, 0xEA, 0x10, 0x05, number])
    return frame(COMMAND, body + bytes([crc8(bytes([COMMAND]) + body, CRC8_COMMAND)]))


def rc(channels):
    """16 channels, 172 to 1811, 11 bits each."""
    bits = sum(value << 11 * i for i, value in enumerate(channels))
    return frame(RC, bits.to_bytes(22, "little"), 0xEE)


def rc_channels(data):
    bits = int.from_bytes(data[3:25], "little")
    return [bits >> 11 * i & 0x7FF for i in range(16)]


def link(up, down, rssi=-50):
    return frame(LINK, struct.pack(">BBBbBBBBBb", -rssi, 0, up, 10, 0, 6, 3, -rssi, down, 10))


def link_quality(data):
    """Up and down in percent, as the module sees them, and the signal at the drone in dBm."""
    dbm = data[3] - 256 if data[3] > 127 else -data[3]  # ELRS sends it negative, others positive
    return data[5], data[11], dbm


def position(data):
    lat, lon, speed, course, alt, sats = struct.unpack(">iiHHHB", data[3:18])
    return {"lat": lat / 1e7, "lon": lon / 1e7, "speed": speed / 36, "course": course / 100, "alt": alt - 1000, "sats": sats}


def attitude(data):
    """Pitch, roll and yaw in radians."""
    return tuple(v / 1e4 for v in struct.unpack(">hhh", data[3:9]))


def text(data):
    return data[3:-1].split(b"\0")[0].decode("latin-1")
