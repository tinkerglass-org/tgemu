# SPDX-License-Identifier: AGPL-3.0-or-later
"""When Betaflight 2026.12 sends which CRSF frame: processCrsf() and initCrsfTelemetry() in telemetry/crsf.c.

The telemetry task runs at 500 Hz (tasks.c, for a CRSF receiver). ELRS never negotiates a baud rate, so frames follow
this clock and not the receiver's ("event driven"), and GPS Extended (0x06) is never sent.
"""

from chain import crsf

CYCLE = 0.1
TASK = 0.002


class Schedule:
    def __init__(self, baro=True, vario=True, height=True, battery=True):
        self.frames = [crsf.ATTITUDE]
        self.frames += [crsf.BARO_ALT] if height else []
        self.frames += [crsf.BATTERY] if battery else []
        self.frames += [crsf.MODE]
        self.frames += [crsf.VARIO] if vario else []
        self.frames += [crsf.HEARTBEAT] * (5 - len(self.frames))
        self.baro = baro
        self.index = 0
        self.last = self.last_baro = self.last_time = -1e9
        self.sent_fix = self.sent_time = None

    def due(self, now, fix, armed):
        """The frame to make in this run of the task. `fix` changes with each report of the GPS."""
        kind = self._due(now, fix, armed)
        if kind is not None:
            self.last = now
        return kind

    def _due(self, now, fix, armed):
        if fix is not None and not armed and fix != self.sent_time and now - self.last_time > 30:
            self.sent_time, self.last_time = fix, now
            return crsf.GPS_TIME
        if fix is not None and fix != self.sent_fix:
            self.sent_fix = fix
            return crsf.GPS
        if self.baro and now - self.last_baro > CYCLE:
            self.last_baro = now
            return crsf.BARO
        if now < self.last + CYCLE / len(self.frames):
            return None
        kind = self.frames[self.index]
        self.index = (self.index + 1) % len(self.frames)
        return kind
