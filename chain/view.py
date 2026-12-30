# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu view: the run is on another computer (local.toml, [view]), the page in the browser here. One ssh does both."""

import shlex
import subprocess
import sys

from chain import page, run
from chain.paths import RUNS, local

SAID = local().get("view", {})
HOST, FOLDER = SAID.get("host"), SAID.get("folder", "tgemu")


def where():
    """On the other computer: "run PORT" for the newest run there is, else "free PORT"."""
    for sock in sorted(RUNS.glob("*/ctl.sock"), reverse=True):
        port = sock.parent / "port"
        if port.exists() and run.answers(sock):
            print("run", port.read_text())
            return
    print("free", page.free_port(8178))


def view(scenario, stored=None):
    """The run going on there; with a scenario, or when there is none, one started there. `stored`: name of a run, or "last"."""
    if not HOST:
        sys.exit("view needs the other computer in local.toml: [view], host = NAME (local.example.toml)")
    said = subprocess.run(["ssh", HOST, f"cd {FOLDER} && ./tgemu where"], check=False, capture_output=True, text=True)
    if said.returncode:
        sys.exit(f"{HOST}: {said.stderr.strip()}")
    what, there = said.stdout.split()
    if scenario and what == "run":
        sys.exit(f"a run is going on {HOST} already: ./tgemu view without a scenario shows it")
    if stored is not None:
        what, there = "stored", int(there) + (what == "run")
    here = page.free_port(int(there))
    tunnel = ["ssh", "-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{here}:127.0.0.1:{there}"]
    if what == "run":
        print(f"the run on {HOST}: http://127.0.0.1:{here}/   Ctrl+C closes the view, not the run", flush=True)
        tunnel += ["-N", HOST]
    elif stored is not None:
        print(f"stored runs on {HOST}: http://127.0.0.1:{here}/   Ctrl+C ends it", flush=True)
        name = "" if stored == "last" else shlex.quote(stored)
        tunnel += ["-tt", "-q", HOST, f"cd {FOLDER} && ./tgemu page {name} --port {there} >/dev/null"]
    else:
        print(f"starting on {HOST}: http://127.0.0.1:{here}/   Ctrl+C ends it", flush=True)
        tunnel += ["-tt", "-q", HOST, f"cd {FOLDER} && ./tgemu run {scenario or 'flight'} --port {there} >/dev/null"]
    try:
        return subprocess.run(tunnel, check=False).returncode
    except KeyboardInterrupt:
        return 0
