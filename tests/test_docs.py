# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the documents say is there: the packages, the files they link to, and the commands and scenarios of ./tgemu."""

import re
import sys

from chain.cli import options
from chain.paths import ROOT
from setup import system

PAGES = [ROOT / name for name in ("README.md", "CONTRIBUTING.md", "AGENTS.md")] + sorted((ROOT / "docs").glob("*.md"))
PAGES += sorted((ROOT / ".agents/skills").glob("*/SKILL.md"))


def main():
    wrong = []
    for name, family in (("README.md", 0), ("README.md", 1), (".devcontainer/Dockerfile", 0), (".github/workflows/ci.yml", 0)):
        packages = system.how_to_install(system.NEEDED, family).split("install ")[1].removeprefix("--no-install-recommends ")
        if packages not in (ROOT / name).read_text():
            wrong.append(f"{name}: not setup/system.py's packages: {packages}")
    for_pages = system.how_to_install(system.FOR_BROWSER, 0).split("recommends ")[1]
    if for_pages not in (ROOT / ".devcontainer/Dockerfile").read_text():
        wrong.append(f".devcontainer/Dockerfile: not setup/system.py's FOR_BROWSER: {for_pages}")
    commands = next(action.choices for action in options()._actions if action.dest == "todo") or {}
    scenarios = {path.stem for path in (ROOT / "scenarios").glob("*.toml")}
    for page in PAGES:
        text, name = page.read_text(), page.relative_to(ROOT)
        for link in re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", text):
            if not (page.parent / link).exists():
                wrong.append(f"{name}: there is no {link}")
        for command, word in re.findall(r"\./tgemu ([a-z]+)(?: ([a-z][a-z-]*))?", text):
            if command not in commands:
                wrong.append(f"{name}: there is no ./tgemu {command}")
            if command in ("run", "check", "two") and word and word not in scenarios:
                wrong.append(f"{name}: ./tgemu {command}: there is no scenario {word}")
    print("\n".join(wrong) or f"{len(PAGES)} documents: ok")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
