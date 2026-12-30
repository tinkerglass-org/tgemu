# SPDX-License-Identifier: AGPL-3.0-or-later
"""TinkerGlass in the VM: the platform's own `tg` installs and starts it over ADB, as on goggles (goggles/tg.py). The page reads files, so
what it tells of TinkerGlass is brought out of the VM, to the same names below a folder of the run.
"""

import fcntl
import json
import pathlib
import re

from dji.build import PLATFORM, compiler
from goggles.seen import DATA, VENDOR

MARK = "\x01"  # before the name of each file, and at the end
FILES = f"{DATA}/state/armed {DATA}/state/attempts {DATA}/state/last_crash {DATA}/run/health {DATA}/log/tinkerglass.log {VENDOR}/*/index"
# The session's file outlives a VM that ended, and its tgd does not.
READ = rf"""
give() {{ [ -f "$1" ] && echo "{MARK}$1" && tail -c 60000 "$1" && echo; }}
for f in {FILES}; do give $f; done
tgd=$(sed -n 's/.*tgd=\([0-9]*\).*/\1/p' {DATA}/run/session 2>/dev/null)
[ -n "$tgd" ] && [ "$(cat /proc/$tgd/comm 2>/dev/null)" = tgd ] && give {DATA}/run/session
echo "{MARK}"
"""


def bundle():
    """What ./tgemu setup dji built."""
    return next(iter(sorted((PLATFORM / "out").glob("tinkerglass-*dji.zip"))), None)


def way_in(env):
    """For goggles.json: `tg` of the same platform, and Android's compiler, without which it asks GitHub for a part of itself."""
    return {
        "enter": ["adb", "shell"],
        "platform": str(PLATFORM),
        "tg": {**env, "ANDROID_NDK_HOME": str(compiler()[1]), "TG_VERSION_SUFFIX": "dji"},
    }


class Outside:
    def __init__(self, machine):
        self.machine, self.top = machine, machine.folder / "seen"
        lock = self.path(f"{DATA}/run/session.lock")
        lock.parent.mkdir(parents=True)
        self.lock = open(lock, "w")
        fcntl.flock(self.lock, fcntl.LOCK_EX)  # so goggles/seen.py believes the session's file, which is here only while there is one

    def path(self, inside):
        return pathlib.Path(f"{self.top}{inside}")

    def look(self):
        """Did the VM answer? If so, the files are now as they are in it."""
        said = self.machine.ask("shell", READ)
        if not said.endswith(MARK):
            return False
        there = dict(part.split("\n", 1) for part in said.split(MARK)[1:-1])
        for name, text in there.items():
            file = self.path(name)
            file.parent.mkdir(parents=True, exist_ok=True)
            new = file.with_name(f".{file.name}")
            new.write_text(text.rstrip("\n") + "\n")
            new.replace(file)
        for file in [file for file in self.top.rglob("*") if file.is_file() and file.name != "session.lock"]:
            if f"/{file.relative_to(self.top)}" not in there:
                file.unlink()
        return True

    def first(self):
        """The words for `tg` that make TinkerGlass run: none when it starts by itself, no upload when the VM has what was built."""
        index = self.path(f"{VENDOR}/current/index")
        installed = index.read_text() if index.exists() else ""
        files = re.findall(r'"sha256": "(\w{64})"', (PLATFORM / "out/bundle.json").read_text())
        if not all(file in installed for file in files):
            return ["dev", "push", f"--bundle={bundle()}", "--yes"]
        return [] if self.by_itself() else ["start"]

    def by_itself(self):
        """Does tgd start it at power-on? It pauses that after so many starts that failed."""
        tried = self.path(f"{DATA}/state/attempts")
        most = json.loads((PLATFORM / "contract/device.json").read_text())["limits"]["boot_attempts_max"]
        return self.path(f"{DATA}/state/armed").exists() and not (tried.exists() and int(tried.read_text()) >= most)
