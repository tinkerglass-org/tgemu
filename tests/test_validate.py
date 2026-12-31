# SPDX-License-Identifier: AGPL-3.0-or-later
"""`./tgemu goggles validate FOLDER` on a mod with a web panel copied from the stack: panel build, install, a setting
and its restore, its page, logs, the performance probe, and a stop/start cycle."""

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

from chain.paths import ROOT
from goggles.build import PLATFORM
from setup import mods


def main():
    source = mods.folder(PLATFORM, "themes")
    with tempfile.TemporaryDirectory(prefix="tgemu-validate-") as name:
        folder = pathlib.Path(name) / "mod"
        shutil.copytree(source, folder)
        done = subprocess.run(
            [sys.executable, str(ROOT / "tgemu"), "goggles", "validate", str(folder), "--seconds", "2", "--settings", "1", "--json"],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert done.returncode == 0, done.stdout[-1200:] + done.stderr[-800:]
        report = json.loads(done.stdout.strip().splitlines()[-1])
        assert report["mod"] == "themes" and not report["faults"], report
        assert report["settings"] and "performance" in report, report
        assert any(line.startswith("setting ") and " restored to " in line for line in report["ok"]), report["ok"]
        assert report["performance"]["total"]["rss_kb"] > 0, report["performance"]
        assert any("starts again healthy" in line for line in report["ok"]), report["ok"]
    print("all good")


if __name__ == "__main__":
    main()
