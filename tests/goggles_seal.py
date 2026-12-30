# SPDX-License-Identifier: AGPL-3.0-or-later
"""Can `tg` reach other goggles than the rig's? Looks out of the seal (tg.py) with what a USB library and adb would use:
python -m goggles.test_seal
"""

import socket
import subprocess
import sys
import time

from goggles.tg import SEAL, sealed

LOOK = r"""
import glob, os, socket, sys
found = [p for way in ("/dev/bus/usb/*", "/sys/bus/usb/devices/*", "/sys/class/*", "/run/udev/*") for p in glob.glob(way)]
for tty in glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*") + glob.glob("/dev/hidraw*"):
    found += [tty] if os.stat(tty).st_rdev != os.stat("/dev/null").st_rdev else []
for port in map(int, sys.argv[1:]):  # adb's server, and one that is surely there
    s = socket.socket()
    found += [f"port {port}"] if not s.connect_ex(("127.0.0.1", port)) else []
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
found += ["a way out"] if not s.connect_ex(("192.0.2.1", 9)) else []
print(found)
"""


def main():
    goggles = subprocess.Popen(["unshare", "-Urn", "sleep", "30"])
    time.sleep(0.3)
    try:
        with socket.create_server(("127.0.0.1", 0)) as host:
            look = ["python3", "-c", LOOK, "5037", str(host.getsockname()[1])]
            open_air = subprocess.run(look, capture_output=True, text=True, check=True).stdout.strip()
            assert "port" in open_air and "/sys/class" in open_air, f"the look itself is blind: {open_air}"
            inside = subprocess.run([*sealed(goggles.pid), *look], capture_output=True, text=True, check=False)
        assert inside.stdout.strip() == "[]", f"in sight of tg: {inside.stdout}{inside.stderr}"
        # the seal without the goggles' network has to refuse
        broken = subprocess.run(
            ["unshare", "-Urm", "bash", "-c", SEAL, "seal", "0", "echo", "ran"], capture_output=True, text=True, check=False
        )
        assert broken.returncode == 99 and "ran" not in broken.stdout, f"a broken seal went on: {broken}"
    finally:
        goggles.kill()
    print("tg sees no USB, no network and no adb server of this PC: ok")


sys.exit(main())
