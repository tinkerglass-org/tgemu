# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mods that go into a tree of the platform. Two kinds of tree: one whose stack.json names them, and has Network, Screen Cast and PC
Display in its own mods/; and one with Network in its core (device/core/network) and no mods, which gets those of sources.toml.
"""

import json

from chain.paths import local
from setup import fetch
from setup.manifest import pinned, source

RELEASED = (
    "aircraft_list",
    "analog",
    "background",
    "crashtest",
    "osd_fonts",
    "pcdisplay",
    "qol",
    "screencast",
    "sounds",
    "template",
    "themes",
)


def released(name):
    """Analog has two sources: that of the pinned platform, and a release. A [source.analog] in local.toml takes the place of both."""
    if name != "analog":
        return source(name)
    one = source("analog_released")
    return pinned("analog", one.url, one.commit) if "analog" in local().get("source", {}) else one


def network_in_core(tree):
    return (tree / "device/core/network").exists()


def folder(tree, name):
    """Where a mod's sources lie in a tree."""
    beside = tree / "mods-external" / name
    return beside if beside.exists() else tree / "mods" / name


def bring(tree, names=RELEASED):
    """Copies them in. {name: (its folder, the command that makes what it has no copy of in git)}."""
    stack = tree / "stack.json"
    if not stack.exists() and not network_in_core(tree):
        return {}  # upstream's before the move: all in its own tree
    if not stack.exists():
        return {name: (fetch.copy(released(name), tree / "mods" / name), "") for name in names if not (tree / "mods" / name).exists()}
    out = {}
    for name, mod in json.loads(stack.read_text())["mods"].items():
        out[name] = (fetch.copy(pinned(name, mod["url"], mod["rev"]), tree / "mods-external" / name), mod.get("make", ""))
    stack.unlink()  # else the build fetches the mods by itself
    return out
