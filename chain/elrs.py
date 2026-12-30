# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runs one of TXSIM's two programs, ELRS 4.1.0's own firmware on a simulated SX1280.

./tgemu setup makes them. What they are told, and nothing of theirs, is here: ports and settings go in through the
environment (see elrs/run.sh there), the two JSON files are ELRS's own format (ExpressLRS/Targets).
"""

import hashlib
import json
import os
import pathlib
import subprocess
import sys

from chain.part import HOST
from chain.paths import BUILD

FOLDER = BUILD / "txsim"
PINS = {
    "serial_rx": 3,
    "serial_tx": 1,
    "radio_busy": 1,
    "radio_dio1": 2,
    "radio_miso": 12,
    "radio_mosi": 13,
    "radio_nss": 15,
    "radio_rst": 4,
    "radio_sck": 14,
}
GAIN = 24  # dB, of the simulated amplifier
POWERS = {"tx": [10, 14, 17, 20, 24], "rx": [10, 14, 17, 20]}  # dBm: 10 25 50 100 250 mW
CLOCK = {"tx": -6, "rx": 9}  # ppm: two crystals are never equal


def launch(kind, part, wires):
    """`wires` are the serial ports: {0: "IP:PORT" or "listen:PORT"}. Returns the process."""
    program = FOLDER / f"elrs-{kind}"
    if not program.exists():
        sys.exit("ELRS is not built: ./tgemu setup elrs")
    folder = pathlib.Path(part.folder) / f"elrs-{kind}"
    folder.mkdir(exist_ok=True)
    powers = [dbm - GAIN for dbm in POWERS[kind]]
    (folder / "hardware.json").write_text(
        json.dumps(
            {
                **PINS,
                "power_min": 0,
                "power_high": len(powers) - 1,
                "power_max": len(powers) - 1,
                "power_default": 3,
                "power_control": 0,
                "power_values": powers,
            }
        )
    )
    phrase = hashlib.md5(b'-DMY_BINDING_PHRASE="tgemu"').digest()[:6]
    (folder / "options.json").write_text(json.dumps({"uid": list(phrase), "wifi-on-interval": -1, "domain": 0}))
    mine, other = (part.ports[f"radio_{k}"] for k in ((kind, "rx" if kind == "tx" else "tx")))
    env = {
        **os.environ,
        "ELRS_PPM": str(CLOCK[kind]),
        "ELRS_AIR": f"{mine}:{other}",
        "ELRS_PA_GAIN": str(GAIN),
        "ELRS_BIND": HOST,
        **{f"ELRS_PORT{n}": wire for n, wire in wires.items()},
    }
    return subprocess.Popen([program], cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr)
