# SPDX-License-Identifier: AGPL-3.0-or-later
"""The performance probe: it samples the emulated goggles' processes, attributes them to the mods and parts, and a budget fails."""

import json
import pathlib
import subprocess
import sys
import tempfile

from chain.paths import ROOT
from goggles import perf


def main():
    with tempfile.TemporaryDirectory(prefix="tgemu-perf-") as name:
        folder = pathlib.Path(name)
        budget = folder / "budget.json"
        budget.write_text(json.dumps({"cpu_percent": 0.001, "updates_per_s": 1e6, "parts": {"network": {"required": True}}}))
        done = subprocess.run(
            [sys.executable, str(ROOT / "tgemu"), "goggles", "perf", "--seconds", "3", "--json", "--budget", str(budget)],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert done.returncode == 1 and "over budget" in done.stdout, done.stdout + done.stderr
        line = next(line for line in done.stdout.splitlines() if line.startswith("{"))
        result = json.loads(line)
        assert result["seconds"] > 2.5 and result["total"]["rss_kb"] > 0, result
        assert "core.tgd" in result["parts"] or "dji.ui" in result["parts"], result["parts"]
        assert result["updates_per_s"] >= 0 and result["key_ms"] is not None, result
        assert result.get("goggles_cpu_scale", 0) > 0, result
        assert perf.budget_failures(result, {}) == []
        assert any("updates_per_s" in x for x in perf.budget_failures(result, {"updates_per_s": 1e6}))
        assert not any(
            "network" in x for x in perf.budget_failures(result, {"parts": {"network": {"cpu_percent": 1000, "required": False}}})
        )
    print("all good")


if __name__ == "__main__":
    main()
