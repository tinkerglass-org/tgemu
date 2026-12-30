# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stands in for the goggles: takes the telemetry and does nothing with it."""

import asyncio

from chain.part import Part, udp

part = Part()


async def main():
    await udp(None, part.ports["wifi"])
    await asyncio.Event().wait()


part.run(main)
