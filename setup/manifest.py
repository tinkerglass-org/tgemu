# SPDX-License-Identifier: AGPL-3.0-or-later
"""What sources.toml says, with what local.toml puts in its place."""

import dataclasses
import functools
import pathlib
import platform
import tomllib

from chain.paths import ROOT, SOURCES, local


class Missing(Exception):
    """Something that has to be there first. Its text says what to do."""


@dataclasses.dataclass(frozen=True)
class Source:
    name: str
    url: str
    commit: str
    version: str = ""
    path: pathlib.Path | None = None  # a checkout of the user's; without a commit it is taken as it lies there

    @property
    def folder(self):
        return SOURCES / self.name

    @property
    def there(self):
        return bool(self.path or self.commit)


@dataclasses.dataclass(frozen=True)
class Tool:
    name: str
    version: str
    url: str
    sha256: str


@functools.cache
def read():
    return tomllib.loads((ROOT / "sources.toml").read_text())


def source(name):
    """A source by its name in sources.toml. One that is not published has neither commit nor path until local.toml gives it one."""
    said, mine = read()["source"][name], local().get("source", {}).get(name, {})
    path = pathlib.Path(mine["path"]).expanduser().resolve() if "path" in mine else None
    if path and not path.exists():
        raise Missing(f"local.toml: {name}: there is no {path}")
    commit = mine.get("commit", "" if path else said.get("commit", ""))
    return Source(name, mine.get("url", said["url"]), commit, said.get("version", ""), path)


def pinned(name, url, commit):
    """A source that another one names, as the platform's stack.json does with its mods. local.toml can replace it too."""
    mine = local().get("source", {}).get(name, {})
    path = pathlib.Path(mine["path"]).expanduser().resolve() if "path" in mine else None
    return Source(name, mine.get("url", url), mine.get("commit", "" if path else commit), "", path)


def tool(name):
    said = read()["tool"][name]
    machine = platform.machine()
    archive = said.get(machine) or said.get("any")
    if not archive:
        raise Missing(f"{name}: sources.toml has none for {machine}")
    return Tool(name, said["version"], archive["url"], archive["sha256"])
