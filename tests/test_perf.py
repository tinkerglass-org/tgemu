# SPDX-License-Identifier: AGPL-3.0-or-later
"""The performance probe: it samples the emulated goggles' processes, attributes them to the mods and parts, and a budget fails."""

import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

from chain.paths import ROOT
from goggles import perf, run


def of(pid, ticks, rss, began=1):
    return {pid: {"began": began, "ticks": ticks, "rss_kb": rss, "threads": 1, "fds": 2}}


def numbers():
    """What summarize and budget_failures make of scans that are made up."""
    samples = [
        {"a": of(1, 100, 10) | of(2, 50, 20), "b": of(3, 5, 7)},
        {"a": of(1, 110, 90) | of(2, 55, 30) | of(4, 8, 1), "b": of(3, 6, 7)},
        {"a": of(1, 120, 10) | of(2, 3, 20, began=9)},
    ]
    parts, cpu, rss = perf.summarize(samples, 2.0)
    assert parts["a"]["cpu_s"] == round((20 + 5 + 8 + 3) / perf.TICKS, 3), "ended, new and reused process numbers count"
    assert parts["a"]["rss_kb"] == 121 and parts["a"]["processes"] == 2 and rss == 128, (parts, rss)
    assert parts["b"]["processes"] == 0 and cpu == 37 / perf.TICKS, (parts, cpu)
    result = {"parts": parts, "total": {"cpu_percent": 1.0, "rss_kb": rss}, "updates_per_s": 5.0, "key_ms": None}
    for budget, want in (
        ({"rss_kb": 128, "updates_per_s": 5}, None),
        ({"rss_kb": 127}, "total rss_kb: 128.0 > 127"),
        ({"key_ms": 500}, "key_ms: not measured, limit 500"),
        ({"cpu_percent": 99}, "total cpu_percent: not measured, limit 99"),
        ({"cpu": 99}, "cpu: no such limit"),
        ({"parts": {"b": {}}}, "b: not running"),
        ({"parts": {"b": {"required": False}}}, None),
        ({"parts": {"a": {"rss_kb": 120}}}, "a rss_kb: 121.0 > 120"),
    ):
        assert perf.budget_failures(result, budget) == ([want] if want else []), (budget, perf.budget_failures(result, budget))


def beside_a_flight():
    """A flight in the air lies behind the goggles' picture. Saying so must not get into the JSON."""
    out = io.StringIO()
    video = pathlib.Path("20260101-000000-1-flight/video")
    with mock.patch.object(run, "flight", return_value=video), mock.patch.object(run, "Machine"), contextlib.redirect_stdout(out):
        run.ours()
    assert not out.getvalue(), out.getvalue()


def main():
    numbers()
    beside_a_flight()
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
        assert done.returncode == 1 and "over budget" in done.stderr, done.stdout + done.stderr
        result = json.loads(done.stdout)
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
