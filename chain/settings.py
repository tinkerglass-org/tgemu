# SPDX-License-Identifier: AGPL-3.0-or-later
"""The settings of the ELRS module over CRSF, as its script on the radio reads and writes them.

ExpressLRS 4.1.0: src/lib/CrsfProtocol/CRSFEndpoint.cpp (chunks of a setting), ExpressLRS/Lua for the order of things.
"""

import asyncio
import re

from chain import crsf

MODULE, HANDSET = 0xEE, 0xEA
SELECT = 9


def _text(data):
    end = data.index(0)
    return data[:end].decode("latin-1"), data[end + 1 :]


def _plain(words):
    return re.sub(r"\s*\(.*\)$", "", words).strip().lower()


class Settings:
    """`send` takes a frame for the module; give every frame from the module to `got`."""

    def __init__(self, send):
        self.send = send
        self.answers = asyncio.Queue()
        self.known = {}  # name: (number, choices, index)

    def got(self, frame):
        if frame[2] in (crsf.DEVICE, crsf.ENTRY) and frame[4] == MODULE:
            self.answers.put_nowait(frame)

    async def ask(self, kind, *body, want, tries=8):
        for _ in range(tries):
            while not self.answers.empty():
                self.answers.get_nowait()
            self.send(crsf.frame(kind, bytes([*body]), MODULE))
            try:
                async with asyncio.timeout(0.4):
                    while True:
                        frame = await self.answers.get()
                        if want(frame):
                            return frame
            except TimeoutError:
                continue
        raise TimeoutError("the module does not answer")

    async def read(self, number):
        data, chunk, left = bytearray(), 0, 1
        while left:
            answer = await self.ask(crsf.READ, MODULE, HANDSET, number, chunk, want=lambda f: f[2] == crsf.ENTRY and f[5] == number)
            data, left, chunk = data + answer[7:-1], answer[6], chunk + 1
        if data[1] & 0x7F != SELECT:
            return None
        name, rest = _text(data[2:])
        words, rest = _text(rest)
        self.known.setdefault(name, (number, words.split(";"), rest[0]))
        if self.known[name][0] == number:
            self.known[name] = (number, words.split(";"), rest[0])
        return name

    async def load(self):
        answer = await self.ask(crsf.PING, 0, HANDSET, want=lambda f: f[2] == crsf.DEVICE)
        name, rest = _text(answer[5:-1])
        for number in range(1, rest[12] + 1):
            await self.read(number)
        return f"{name} {'.'.join(map(str, rest[9:12]))}"

    def value(self, name):
        _, choices, index = self.known[name]
        return choices[index]

    async def put(self, name, wanted):
        """Sets it and reads it back until the module says so."""
        number, choices, _ = self.known[name]
        found = [i for i, c in enumerate(choices) if c and _plain(c) == wanted.lower()]
        if not found:
            raise ValueError(f"{name} can be {', '.join(filter(None, choices))}, not {wanted}")
        for _ in range(12):
            if self.known[name][2] == found[0]:
                return self.value(name)
            self.send(crsf.frame(crsf.WRITE, bytes([MODULE, HANDSET, number, found[0]]), MODULE))
            await asyncio.sleep(0.3)
            await self.read(number)
        raise TimeoutError(f"{name} stays at {self.value(name)}")
