# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ./tgemu can do, and its options."""

import argparse
import json
import os
import pathlib
import sys
from typing import Any

from chain.paths import ROOT, RUNS

ABOUT = """Simulates an FPV drone, a RadioMaster TX15 and DJI Goggles 3 on a PC, with their own software where it can run.

  setup [--check]           fetch and build everything (./tgemu setup --help)
  run [SCENARIO]            all three: drone, radio, goggles. `scenarios` lists the others
  drone                     the drone alone: Betaflight, flight model, camera
  radio                     the radio alone: EdgeTX and the ELRS transmitter
  goggles                   the goggles alone: TinkerGlass and its mods, buttons, log, `tg`
  dji                       the goggles with DJI's own menus, from the firmware of your goggles (optional)
  vm                        the goggles' whole firmware in a virtual machine (optional)
runs
  page [RUN]                stored runs
  two [SCENARIO]            the same flight twice at once, one thing changed: --a NAME=VALUE --b NAME=VALUE
  view [SCENARIO]           run on another computer, page here (local.toml)
  replay                    fly a Betaflight blackbox log again
tests
  check [SCENARIO]          cuts each link in turn and looks whether it shows there, and only there
  test [NAME...]            every test (--list names them)
  measure                   rate and age of the telemetry over ELRS
  goggles check             faults and power cuts on the goggles
  diagram                   docs/diagrams again, from parts/devices.toml
"""


def scenarios():
    from chain.run import load, needs
    from setup import recipes

    for path in sorted((ROOT / "scenarios").glob("*.toml")):
        config = load(path.stem, check=False)
        lacks = [name for name in needs(config) if not recipes.built(name)]
        why = f"  [needs {', '.join(lacks)}]" if lacks else ""
        print(f"{path.stem:18s}{config['about']}{why}")
    return 0


def options():
    parser = argparse.ArgumentParser(prog="tgemu", description=ABOUT, formatter_class=argparse.RawDescriptionHelpFormatter)
    todo = parser.add_subparsers(dest="todo", required=True, metavar="COMMAND", help="each has its own --help")
    changes: Any = {"action": "append", "default": [], "metavar": "NAME=VALUE"}

    c = todo.add_parser("run", help="start a flight and show it on a page")
    c.add_argument("scenario", nargs="?", default="flight")
    c.add_argument("--port", type=int, default=8178)
    c.add_argument("--set", **changes, help="over the scenario's: a setting, or a part (radio=plain, see parts/index.toml)")

    for name in ("drone", "radio"):
        c = todo.add_parser(name, help=f"the {name} alone, on a page")
        c.add_argument("--port", type=int, default=8178)
        c.add_argument("--set", **changes)

    c = todo.add_parser("check", help="does a cut link show there, and only there?")
    c.add_argument("scenario", nargs="?", default="standins")
    todo.add_parser("scenarios", help="what run and check can start")

    c = todo.add_parser("page", help="stored runs")
    c.add_argument("run", nargs="?", help="its name in runs/, or a path (default: the last one)")
    c.add_argument("--port", type=int, default=8178)
    c.add_argument("--with-run", action="store_true", help=argparse.SUPPRESS)

    c = todo.add_parser("view", help="the page here, the run on another computer")
    c.add_argument("scenario", nargs="?")
    c.add_argument("--stored", nargs="?", const="last", metavar="RUN", help="stored runs instead, RUN or the last one first")
    c = todo.add_parser("diagram", help="docs/diagrams/devices.svg: how each device is simulated")
    c.add_argument("--check", action="store_true", help="write nothing; exit code 1 if it is old")
    todo.add_parser("where", help="for view: the port of the run here")

    c = todo.add_parser("two", help="one flight twice, with one thing changed")
    c.add_argument("scenario", nargs="?", default="flight")
    c.add_argument("--set", **changes, help="for both")
    c.add_argument("--a", **changes, help="for the first")
    c.add_argument("--b", **changes, help="for the second")
    c.add_argument("--seconds", type=int, default=112)
    c.add_argument("--times", type=int, default=1, help="pairs, each with a seed of its own")
    c.add_argument("--flight", help=argparse.SUPPRESS)

    c = todo.add_parser("test", help="everything that can fail")
    c.add_argument("names", nargs="*", help="only those with one of these in their name")
    c.add_argument("--list", action="store_true", help="only say which there are, and which are left out here and why")
    c.add_argument("--beside", type=int, default=0, help="how many at a time (default: a quarter of the processors)")

    c = todo.add_parser("measure", help="rates and ages over the real ELRS, into runs/measured.jsonl (10 minutes)")
    c.add_argument("--seconds", type=int, default=120)
    c.add_argument("--only", help="only the cases with this in their name")
    c.add_argument("--beside", type=int, default=3, help="how many runs at a time")
    c.add_argument("--case", help=argparse.SUPPRESS)

    todo.add_parser("replay", help="a flight of your own from a Betaflight blackbox log", add_help=False)
    todo.add_parser("goggles", help="the goggles alone; also goggles mod, tg, check, key, snap, sound, build", add_help=False)
    todo.add_parser("dji", help="DJI's own UI with TinkerGlass, from the firmware of your own goggles", add_help=False)
    todo.add_parser("vm", help="the whole firmware of your own goggles in a virtual machine", add_help=False)
    todo.add_parser("setup", help="fetch and build all of it")
    return parser


def main(words):
    if words[:1] == ["goggles"]:  # what follows can be another program's options
        if words[1:2] == ["--rig"]:
            os.environ["TGEMU_RIG"] = words[2]
            del words[1:3]
        from goggles import run as goggles

        return goggles.command(words[1:])
    if words[:1] == ["dji"]:
        from dji import run as dji

        return dji.command(words[1:])
    if words[:1] == ["vm"]:
        from vm import run as vm

        return vm.command(words[1:])
    if words[:1] == ["replay"]:
        from replay import __main__ as replay

        return replay.main(words[1:])
    parser = options()
    if not words:
        parser.print_help()
        return 0
    chosen = parser.parse_args(words)
    try:
        return DO[chosen.todo](chosen)
    except KeyboardInterrupt:
        return 130


def run(chosen):
    from chain import run

    return run.serve(chosen.scenario, chosen.port, run.words(chosen.set))


def drone(chosen):
    from chain import run

    return run.serve(chosen.todo, chosen.port, run.words(chosen.set))


def check(chosen):
    from chain import check

    return check.check(chosen.scenario)


def page(chosen):
    from chain import page

    name = chosen.run or max((p.parent.name for p in RUNS.glob("2*/log.jsonl")), default=None)
    if name is None:
        sys.exit("no stored run yet: ./tgemu run")
    folder = pathlib.Path(name).resolve() if "/" in name else RUNS / name
    if not (folder / "run.json").exists() and not chosen.with_run:
        sys.exit(f"no run {folder}")
    return page.serve(folder, chosen.port, chosen.with_run)


def view(chosen):
    from chain import view

    return view.view(chosen.scenario, chosen.stored)


def where(_):
    from chain import view

    return view.where()


def diagram(chosen):
    from chain import diagram

    return diagram.diagram(chosen.check)


def two(chosen):
    from chain import run, two

    if chosen.flight:
        return two.one(chosen.scenario, json.loads(chosen.flight), chosen.seconds)
    return two.two(chosen.scenario, *map(run.words, (chosen.set, chosen.a, chosen.b)), chosen.seconds, chosen.times)


def test(chosen):
    from tests import all as everything

    return everything.run(chosen.names, chosen.list, chosen.beside)


def measure(chosen):
    from chain import measure

    if chosen.case:
        return measure.one(chosen.case, chosen.seconds)
    return measure.measure(chosen.seconds, chosen.only, chosen.beside)


DO = {f.__name__: f for f in (run, drone, check, page, diagram, view, where, two, test, measure)} | {
    "radio": drone,
    "scenarios": lambda _: scenarios(),
}
