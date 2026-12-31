# SPDX-License-Identifier: AGPL-3.0-or-later
"""Another source, or a branch of the user's that moved: is every part that has it in it built again? And local.toml's word on Analog."""

import dataclasses
import pathlib
import subprocess
import tempfile
from unittest import mock

from setup import fetch, manifest, mods, recipes


def another(name, parts):
    known = recipes.source

    def other(asked):
        return dataclasses.replace(known(asked), commit="0" * 40, path=None) if asked == name else known(asked)

    for part in parts:
        before = recipes.ALL[part].stamp()
        with mock.patch.object(recipes, "source", other):
            assert recipes.ALL[part].stamp() != before, f"{part} would keep the old {name}"


def moved(folder):
    def commit(text):
        who = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
        subprocess.run(["git", "-C", folder, *who, "commit", "-q", "--allow-empty", "-m", text], check=True)

    subprocess.run(["git", "init", "-q", "-b", "main", folder], check=True)
    one = manifest.Source("platform", "", "main", path=folder)
    commit("one")
    before = fetch.state(one)
    assert fetch.state(one) == before
    commit("two")
    assert fetch.state(one) != before, "a branch that moved looks the same"


def analog(folder):
    def with_local(said):
        with mock.patch.object(manifest, "local", lambda: said), mock.patch.object(mods, "local", lambda: said):
            return mods.released("analog")

    mine, pin = {"path": str(folder)}, manifest.read()["source"]["analog_released"]["commit"]
    assert with_local({}).commit == pin
    for name in ("analog", "analog_released"):
        one = with_local({"source": {name: mine}})
        assert (one.path, one.commit) == (folder, ""), f"[source.{name}] in local.toml: {one}"


def main():
    another("analog", ("analog", "goggles", "dji"))
    another("analog_released", ("goggles", "dji"))
    another("platform_before", ("goggles",))
    with tempfile.TemporaryDirectory(prefix="tgemu-setup-") as name:
        folder = pathlib.Path(name).resolve()
        moved(folder)
        analog(folder)
    print("all good")


if __name__ == "__main__":
    main()
