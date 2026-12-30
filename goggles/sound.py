# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the buzzer would sound like, as a WAV: a piezo on a pulse of the duty that each note asks for. /dev/buzzer has a line a note
(goggles/ui/app_util.c).
"""

import array
import io
import math
import wave

RATE = 48000


def notes(text):
    """[(start in seconds, Hz, duty in percent, ms)]"""
    return [
        (float(t), int(hz), int(duty), int(ms)) for t, hz, duty, ms in (line.split() for line in text.splitlines() if line.count(" ") == 3)
    ]


def wav(played, last=None):
    """The notes with their pauses, those longer than a second cut to one. `last`: only the end, in seconds."""
    if last and played:
        played = [n for n in played if n[0] > played[-1][0] - last]
    out, end = array.array("h"), None
    for start, hz, duty, ms in played:
        if end is not None:
            out.extend([0] * int(min(1, max(0, start - end)) * RATE))
        end = start + ms / 1000
        # the first harmonic is what is heard of a piezo: loudest at half (the mod's own model, sounds/patterns.h)
        loud = 14000 * math.sin(math.pi * min(50, duty) / 100)
        for i in range(ms * RATE // 1000):
            phase = i * hz / RATE % 1
            out.append(int(loud * (math.sin(2 * math.pi * phase) + math.sin(6 * math.pi * phase) / 4)))
    file = io.BytesIO()
    with wave.open(file, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE)
        w.writeframes(out.tobytes())
    return file.getvalue()
