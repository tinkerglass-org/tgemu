# SPDX-License-Identifier: AGPL-3.0-or-later
"""DJI's UI as goggles/run.py starts another UI: writes FOLDER/goggles.json once there is a picture, and runs until its standard input
ends. Among the keys, SWIPE is the finger that opens DJI's menu.
"""

import argparse
import json
import os
import pathlib
import signal
import sys
import threading

from chain.paths import TOOLS
from dji.build import HERE, working
from dji.feed import Feed, flight
from dji.sandbox import HOME, Sandbox
from setup.manifest import Missing


def options(parser):
    parser.add_argument("--aircraft", default="o4-pro", help="what the UI is told is flying: o4-pro (default), o4, o3, avata2, ...")
    parser.add_argument(
        "--flight", metavar="RUN", default="auto", help="behind the live view: a stored run, none, or (default) one in the air"
    )
    parser.add_argument(
        "--state",
        type=pathlib.Path,
        default="state",
        metavar="NAME",
        help="the goggles' own files, which stay: a name, or a folder. Each has its own; one UI at a time can use it",
    )
    parser.add_argument("--platform", metavar="CHECKOUT", help="TinkerGlass from this checkout as it lies there, not from sources.toml")
    parser.add_argument("--fresh", action="store_true", help="with empty /data, and a new /vendor")


def serve(chosen):
    ended = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: ended.set())
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # a Ctrl+C is for all: who started this ends it
    threading.Thread(target=lambda: (sys.stdin.read(), ended.set()), daemon=True).start()
    folder = flight(chosen.flight)
    state = chosen.state if chosen.state.is_absolute() or len(chosen.state.parts) > 1 else HOME / chosen.state
    built = working(chosen.platform) if chosen.platform else HERE
    sandbox = Sandbox(chosen.folder, chosen.aircraft, chosen.fresh, linked=bool(folder), state=state.absolute(), built=built)
    feed = Feed(folder, sandbox) if folder else None
    try:
        sandbox.start()
        os.mkfifo(sandbox.dev / "keys")
        threading.Thread(target=sandbox.listen, args=(sandbox.dev / "keys",), daemon=True).start()
        shown = fed = False
        while not ended.wait(0.1):
            if sandbox.ui.poll() is not None:
                print(f"DJI's UI ended with {sandbox.ui.returncode}: see {chosen.folder}/tgd.txt and dji.log", file=sys.stderr)
                return 1
            if not shown and sandbox.drawn():
                about = {
                    "ui": "dji",
                    "frame": str(sandbox.tmp / "frame"),
                    "keys": str(sandbox.dev / "keys"),
                    "net": sandbox.inside(),
                    "root": str(sandbox.state.resolve()),
                    "control": str(sandbox.dev / "control"),
                    "flight": str(sandbox.tmp / "flight"),
                    "can": list(sandbox.does),
                    "platform": str(sandbox.platform),
                    "enter": sandbox.enter(),
                    "first": [],
                    "tg": {"ANDROID_NDK_HOME": str(TOOLS / "ndk"), "TG_VERSION_SUFFIX": "dji"},
                    "private": True,
                }
                new = chosen.folder / "goggles.json.new"
                new.write_text(json.dumps(about))
                new.replace(chosen.folder / "goggles.json")
                shown = True
            if feed and shown and not fed:
                feed.start()
                fed = True
        return 0
    finally:
        if feed:
            feed.end()
        sandbox.end()


def main():
    parser = argparse.ArgumentParser(prog="dji/serve.py")
    options(parser)
    parser.add_argument("folder", type=pathlib.Path)
    try:
        return serve(parser.parse_args())
    except Missing as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
