# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starts the parts of a scenario, keeps their switches, and answers on the control socket until it is stopped."""

import asyncio
import contextlib
import datetime
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import tomllib
from typing import Any

from chain.alone import isolate
from chain.paths import ROOT, RUNS, WORK
from setup import recipes

PARTS = ("flight", "drone", "receiver", "module", "radio", "goggles")
MORE = ("camera", "board")  # only where the scenario has them
HOPS = ("uart", "air", "bay", "usb", "wifi")
PORTS = (
    "fdm",
    "motor",
    "sight",
    "truth",
    "uart",
    "uart_in",
    "bay",
    "bay_in",
    "usb",
    "usb_in",
    "wifi_in",
    "wifi",
    "cast",
)
AIR_WIRE = ("air_down", "air_up", "air_module", "air_receiver")
AIR_INSIDE = ("radio_tx", "radio_rx", "world")
KEEP_RUNS = 20


def word(value):
    """A setting from the command line: true, 3.5 and "1:8" as in a scenario file."""
    try:
        return json.loads(value)
    except ValueError:
        return value


def words(items):
    """["NAME=VALUE", ...] from the command line as settings."""
    return {name: word(value) for name, value in (item.split("=", 1) for item in items)}


def ports_for(names, alone):
    """TCP and UDP port of each name. In a network of our own any will do; else ones that nobody uses now."""
    if alone:
        return {name: 20001 + n for n, name in enumerate(names)}
    held, ports = [], {}
    for name in names:
        while name not in ports:
            tcp, udp = socket.socket(), socket.socket(type=socket.SOCK_DGRAM)
            held += [tcp, udp]
            tcp.bind(("127.0.0.1", 0))
            with contextlib.suppress(OSError):
                udp.bind(("127.0.0.1", tcp.getsockname()[1]))
                ports[name] = tcp.getsockname()[1]
    for s in held:
        s.close()
    return ports


def needs(config):
    """The parts of ./tgemu setup that it runs with."""
    return tuple(dict.fromkeys(one for part in config["parts"].values() for one in part.get("needs", [])))


def load(scenario, changes=None, check=True):
    """A scenario file with every part resolved to what runs in its place. check: end here if one of them is not built."""
    path = ROOT / "scenarios" / f"{scenario}.toml"
    if not path.exists():
        sys.exit(f"no scenario {scenario}: {', '.join(sorted(p.stem for p in path.parent.glob('*.toml')))}")
    index = tomllib.loads((ROOT / "parts/index.toml").read_text())
    data, changes = tomllib.loads(path.read_text()), dict(changes or {})
    for name in {*PARTS, *MORE} & changes.keys():  # --set radio=betaflight
        data["parts"][name] = changes.pop(name)
    parts: dict[str, dict[str, Any]] = {}
    for name in PARTS + tuple(name for name in MORE if name in data["parts"]):
        word = data["parts"][name]
        if word not in index[name]:
            sys.exit(f"{scenario}: {name} can be {', '.join(index[name])}, not {word}")
        parts[name] = {
            "word": word,
            "controls": [],
            "air": False,
            **index[name][word],
        }
    if parts["receiver"]["air"] != parts["module"]["air"]:
        sys.exit(f"{scenario}: receiver and module have to be both real or both stand-ins")
    own = {key: value for part in parts.values() for key, value in part.pop("set", {}).items()}
    config = {"scenario": scenario, "about": data["about"], "parts": parts, "set": {**own, **data.get("set", {}), **changes}}
    if check:
        be_there(config)
    return config


def be_there(config):
    """Ends here if a part is not built, and says how to get it."""
    scenario, lacks = config["scenario"], [name for name in needs(config) if not recipes.built(name)]
    closed = [name for name in lacks if not recipes.available(name)]
    if closed:
        sys.exit(f"{scenario} needs {', '.join(recipes.ALL[name].why for name in closed)}: not published yet")
    if lacks:
        sys.exit(f"{scenario}: not built yet: ./tgemu setup {' '.join(lacks)}")
    log = config["set"].get("log")
    if log and not (WORK / f"replay/{log}.npz").exists():
        sys.exit(f"no flight {log}: ./tgemu replay example makes one, ./tgemu replay add takes a blackbox log of yours")


def answers(path):
    """Is there a run behind this control socket?"""
    with socket.socket(socket.AF_UNIX) as s:
        try:
            s.connect(str(path))
            return True
        except OSError:
            return False


def new_folder(scenario):
    runs = RUNS
    runs.mkdir(exist_ok=True)
    hour_ago = f"{datetime.datetime.now() - datetime.timedelta(hours=1):%Y%m%d-%H%M%S}"
    old = sorted(p for p in runs.glob("2*") if p.name < hour_ago and not (p / "keep").exists())
    for folder in old[:-KEEP_RUNS]:
        if not answers(folder / "ctl.sock"):
            shutil.rmtree(folder, ignore_errors=True)
    folder = runs / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}-{scenario}"
    folder.mkdir()
    return folder


class Run:
    def __init__(self, scenario, changes=None, folder=None, alone=False):
        self.config = load(scenario, changes)
        self.folder = folder or new_folder(scenario)
        self.start = time.monotonic()
        wire = self.config["parts"]["receiver"]["air"]
        self.ports = ports_for(PORTS + (AIR_WIRE if wire else AIR_INSIDE), alone)
        self.air_inside = not wire
        self.hops = HOPS if "board" in self.config["parts"] else tuple(hop for hop in HOPS if hop != "usb")
        self.set = {**self.config["set"], "start": self.start}
        self.parts = tuple(self.config["parts"])
        self.on = dict.fromkeys(self.parts, True)
        self.processes = {}
        self.ready, self.ended = asyncio.Event(), asyncio.Event()
        self.tasks = set()
        (self.folder / "run.json").write_text(
            json.dumps({**self.config, "start": self.start, "at": time.time(), "air_inside": self.air_inside, "hops": self.hops}, indent=1)
        )

    async def spawn(self, name, program):
        config = json.dumps({"ports": self.ports, "set": self.set, "folder": str(self.folder)})
        with open(self.folder / f"{name}.txt", "ab") as errors:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                program,
                config,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=errors,
                env={**os.environ, "PYTHONPATH": str(ROOT)},
                start_new_session=True,
            )
        self.processes[name] = process
        self.keep(self.hear(name, process))

    def keep(self, work):
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def hear(self, name, process):
        """Passes on what a part says, and notes how it ended."""
        async for line in process.stdout:
            said = json.loads(line)
            if said.pop("ready", None):
                self.ready.set()
            else:
                self.note(part=name, **said)
        code = await process.wait()
        if self.processes.get(name) is not process:
            return
        del self.processes[name]
        if name == "wires":
            self.ended.set()
        elif self.on[name]:
            self.note(ev="part", part=name, state="dead", code=code)

    def tell(self, name, line):
        process = self.processes.get(name)
        if process and not process.stdin.is_closing():
            process.stdin.write(json.dumps(line).encode() + b"\n")

    def note(self, **line):
        self.tell("wires", line)

    async def start_part(self, name):
        self.on[name] = True
        await self.spawn(name, ROOT / "parts" / self.config["parts"][name]["run"])
        self.note(ev="part", part=name, state="on")

    async def begin(self):
        await self.spawn("wires", ROOT / "chain/wires.py")
        async with asyncio.timeout(10):
            await self.ready.wait()
        self.note(ev="set", **self.config["set"])
        starts: Any = self.set.get("starts") or {}
        for name in starts:
            if name in self.on:
                self.on[name] = False
        await asyncio.gather(*(self.start_part(name) for name in self.parts if name not in starts))
        for name, after in sorted(starts.items(), key=lambda item: item[1]):
            if name in self.parts:
                self.keep(self.start_later(name, float(after)))
        if after := self.set.get("arm_after"):
            self.keep(self.arm(after))
        await asyncio.start_unix_server(self.controlled, self.folder / "ctl.sock")

    async def start_later(self, name, after):
        await asyncio.sleep(max(0.0, after))
        if not self.on[name]:
            await self.start_part(name)

    async def arm(self, seconds):
        await asyncio.sleep(seconds)
        self.change({"armed": True})

    async def controlled(self, reader, writer):
        async for line in reader:
            try:
                await self.control(json.loads(line))
                writer.write(b"ok\n")
            except (KeyError, TypeError, ValueError) as error:
                writer.write(f"not understood: {error!r}\n".encode())
        writer.close()

    async def control(self, line):
        """{"set": {...}}, {"hop": NAME, "on"/"loss"/"delay": ...}, {"part": NAME, "on": true or false}, {"stop": true}"""
        if line.get("stop"):
            self.ended.set()
        elif "set" in line:
            self.change(line["set"])
        elif "hop" in line:
            if line["hop"] not in self.hops:
                raise ValueError(line["hop"])
            self.note(ev="set", **line)
            if line["hop"] == "air" and self.air_inside and "on" in line:
                self.change({"air": line["on"]})
        elif self.on[line["part"]] != line["on"]:
            await self.switch(line["part"], line["on"])

    def change(self, new):
        self.set.update(new)
        self.note(ev="set", **new)
        for name in self.parts:
            self.tell(name, new)

    async def switch(self, name, on):
        self.on[name] = on
        if on:
            await self.start_part(name)
            return
        self.note(ev="part", part=name, state="off")
        if process := self.processes.pop(name, None):
            process.kill()

    async def stop(self):
        going, self.processes = list(self.processes.values()), {}
        for process in going:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        await asyncio.gather(*(process.wait() for process in going))
        await asyncio.gather(*self.tasks, return_exceptions=True)
        (self.folder / "ctl.sock").unlink(missing_ok=True)


@contextlib.asynccontextmanager
async def running(scenario, changes=None, folder=None, alone=False):
    run = Run(scenario, changes, folder, alone)
    try:
        await run.begin()
        yield run
    finally:
        await run.stop()


async def until_stopped(scenario, changes, folder, alone):
    loop = asyncio.get_running_loop()
    async with running(scenario, changes, folder, alone) as run:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(sig, run.ended.set)
        await run.ended.wait()


def serve(scenario, port, changes):
    """The page starts first: it stays in the computer's own network, where a browser can reach it."""
    load(scenario, changes)
    folder = new_folder(scenario)
    page = subprocess.Popen(
        [sys.executable, ROOT / "tgemu", "page", folder, "--port", str(port), "--with-run"], stdin=subprocess.PIPE, start_new_session=True
    )
    print(f"{scenario}, log in {folder / 'log.jsonl'}, Ctrl+C ends it", flush=True)
    try:
        asyncio.run(until_stopped(scenario, changes, folder, isolate()))
    finally:
        page.kill()
