# SPDX-License-Identifier: AGPL-3.0-or-later
"""Another Analog mod in local.toml: is every part that has the mod in it built again?"""

import dataclasses
from unittest import mock

from setup import recipes


def main():
    known = recipes.source

    def other(name):
        return dataclasses.replace(known(name), commit="0" * 40, path=None) if name == "analog" else known(name)

    for name in ("analog", "goggles", "dji"):
        before = recipes.ALL[name].stamp()
        with mock.patch.object(recipes, "source", other):
            assert recipes.ALL[name].stamp() != before, f"{name} would keep the old mod"
    print("all good")


if __name__ == "__main__":
    main()
