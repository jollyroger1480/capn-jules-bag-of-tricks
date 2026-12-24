"""Tests for `bag fleet` timing-session lock/unit/process rules and exit code 75."""
from __future__ import annotations

import fcntl
from pathlib import Path

import pytest

from bag_of_tricks import fleet_ops
from bag_of_tricks.cli import main as cli_main


def test_held_timing_lock_distinguishes_exclusive_from_shared(tmp_path: Path) -> None:
    lock_file = tmp_path / ".floor-referee.lock"
    lock_file.touch()
    if not Path("/proc/locks").exists():
        pytest.skip("no /proc/locks on this kernel")
    assert fleet_ops.held_timing_lock([str(lock_file)]) is None
    with open(lock_file, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        assert fleet_ops.held_timing_lock([str(lock_file)]) == str(lock_file)
        fcntl.flock(fh, fcntl.LOCK_SH)
        assert fleet_ops.held_timing_lock([str(lock_file)]) is None


def test_timing_session_units_and_processes() -> None:
    fcfg = {
        "timing_locks": [],
        "timing_units": ["bench-drain-referees.service"],
        "timing_loops": ["drain-referees.sh"],
        "timing_tools": ["bench_floor", "bench-floor"],
    }
    assert fleet_ops.timing_session(fcfg, units={"bench-canary-referee.service": "active"}) is None
    assert fleet_ops.timing_session(fcfg, units={"bench-drain-referees.service": "active"}) == "bench-drain-referees.service active"
    assert fleet_ops.timing_session(fcfg, argv_list=[["/bin/bash", "/opt/bin/drain-referees.sh"]]) == "drain-referees.sh running"
    assert fleet_ops.timing_session(
        fcfg, argv_list=[["python3", "/opt/bin/bench-floor", "--config", "/c/parser.toml", "referee"]]
    ) == "referee running"
    assert fleet_ops.timing_session(
        fcfg, argv_list=[["python3", "/opt/bin/bench-floor", "--config", "/c/parser-triage.toml", "referee"]]
    ) == "triage running"
    assert fleet_ops.timing_session(
        fcfg, argv_list=[["python3", "-m", "bench_floor.canary", "--machine", "builder-a"]]
    ) is None


def test_bag_fleet_pick_skips_timing_hosts_and_exits_75_when_all_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text('{"locations": {"local_host": "hub"}}', encoding="utf-8")

    rows = [
        {"host": "hub", "online": True, "load1": 0.1, "load_ratio": 0.01, "cpus": 16,
         "mem_avail_mb": 24000, "root_disk_pct": 40.0, "timing": "referee lock held"},
        {"host": "builder-a", "online": True, "load1": 0.8, "load_ratio": 0.1, "cpus": 8,
         "mem_avail_mb": 12000, "root_disk_pct": 30.0, "timing": None},
    ]
    monkeypatch.setattr(fleet_ops, "probe_fleet", lambda cfg=None: rows)
    assert cli_main(["--config", str(cfg_file), "fleet", "pick"]) == 0
    assert capsys.readouterr().out.startswith("builder-a")

    rows[1]["timing"] = "triage running"
    assert cli_main(["--config", str(cfg_file), "fleet", "pick"]) == 75
    assert "no host has room" in capsys.readouterr().err


def test_probe_local_executes_cleanly() -> None:
    row = fleet_ops.ask_host(None, fleet_ops.fill_config(fleet_ops.PROBE_TEMPLATE, {"timing_locks": [], "timing_tools": ["bench_floor"]}))
    assert row["online"] is True and row["cpus"] >= 1 and "timing" in row
