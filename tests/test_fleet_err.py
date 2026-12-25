"""Tests for `bag fleet err` (mocked fleet probes + real remote ERR_PY subprocess execution)."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bag_of_tricks import fleet_ops, fleet_view
from bag_of_tricks.cli import main as cli_main

FAKE_TOKEN = "sk-" + "a1b2" * 10
FAKE_GH = "ghp_" + "X9y8" * 9


def _cfg(*hosts: str, status_hosts: tuple[str, ...] = ("laptop-wsl",)) -> dict:
    return {
        "locations": {
            "local_host": "tv",
            "ssh_hosts": [{"name": h, "ssh_target": h} for h in hosts],
        },
        "fleet": {
            "status_hosts": list(status_hosts),
            "timing_locks": [],
            "timing_units": [],
            "timing_loops": [],
            "timing_tools": [],
        },
    }


@pytest.fixture
def cfg_file(tmp_path: Path) -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(_cfg("dell", "office", "retro")), encoding="utf-8")
    return p


def test_validate_since_and_lines() -> None:
    assert fleet_view.validate_since("24h") == ("24h", "-24h")
    assert fleet_view.validate_since("-6h") == ("-6h", "-6h")
    assert fleet_view.validate_since("15m") == ("15m", "-15m")
    assert fleet_view.validate_since("2d") == ("2d", "-2d")
    assert fleet_view.validate_since("1w") == ("1w", "-1w")
    assert fleet_view.validate_since("TODAY") == ("today", "today")
    assert fleet_view.validate_since("yesterday") == ("yesterday", "yesterday")
    assert fleet_view.validate_since("2026-12-25") == ("2026-12-25", "2026-12-25")
    assert fleet_view.validate_since("2026-12-25 10:00:00") == ("2026-12-25 10:00:00", "2026-12-25 10:00:00")
    assert fleet_view.validate_since("2026-12-25T10:00:00-05:00") == (
        "2026-12-25T10:00:00-05:00",
        "2026-12-25T10:00:00-05:00",
    )

    for bad in (
        "",
        "   ",
        "0h",
        "-0d",
        "--exec=evil",
        "-u foo",
        "24h; rm -rf /",
        "24h && id",
        "$(whoami)",
        "`id`",
        "24h\n--help",
        "next week",
        "2026-99-99",
    ):
        with pytest.raises(ValueError):
            fleet_view.validate_since(bad)

    assert fleet_view.validate_lines(1) == 1
    assert fleet_view.validate_lines(40) == 40
    assert fleet_view.validate_lines(200) == 200
    for bad_lines in (0, -5, 201, True):
        with pytest.raises(ValueError):
            fleet_view.validate_lines(bad_lines)  # type: ignore[arg-type]


def test_err_fleet_mocked_all_host_states_and_redaction(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict = {}

    def fake_ask_fleet(cfg, hosts, script, *, limit_sec=10):
        captured["hosts"] = hosts
        captured["script"] = script
        captured["limit_sec"] = limit_sec
        return [
            {
                "host": "tv",
                "local": True,
                "online": True,
                "timing": None,
                "skipped_reason": None,
                "failed_units": ["bad.service", f"user:leak-{FAKE_TOKEN}.service"],
                "journal": (
                    "2026-12-25T17:40:00-05:00 tv app[1]: ERROR disk timeout\n"
                    "2026-12-25T17:40:00-05:00 tv app[1]: ERROR disk timeout\n"
                    f"2026-12-25T17:40:01-05:00 tv app[1]: \x1b[31mERROR auth failed token={FAKE_TOKEN}\x1b[0m\n"
                ),
            },
            {
                "host": "dell",
                "ssh_target": "dell",
                "online": True,
                "timing": "referee lock held",
                "skipped_reason": "timing active; journalctl skipped",
                "failed_units": ["perf.service"],
                "journal": "",
            },
            {
                "host": "office",
                "ssh_target": "office",
                "online": True,
                "timing": None,
                "skipped_reason": None,
                "failed_units": [],
                "journal": "",
            },
            {
                "host": "retro",
                "ssh_target": "retro",
                "online": False,
                "reachable": False,
                "error": f"Connection timed out key={FAKE_GH}",
            },
            {
                "host": "laptop-wsl",
                "ssh_target": "laptop-wsl",
                "online": True,
                "timing": None,
                "skipped_reason": "no systemd",
                "failed_units": [],
                "journal": "",
            },
        ]

    monkeypatch.setattr(fleet_view, "ask_fleet", fake_ask_fleet)

    assert cli_main(["--config", str(cfg_file), "fleet", "err", "--since", "6h", "--lines", "25"]) == 0
    out = capsys.readouterr().out
    assert "--since=-6h" not in captured["script"] or "'-6h'" in captured["script"]
    assert "25" in captured["script"]
    assert [h[0] for h in captured["hosts"]] == ["tv", "dell", "office", "retro", "laptop-wsl"]

    assert "# fleet err (since 6h, max 25 lines/host)" in out
    assert "tv" in out and "failed (2): bad.service" in out and "2 err line(s)" in out
    assert "ERROR disk timeout  (x2)" in out
    assert "2026-12-25T17:40:01 app[1]: ERROR auth failed" in out
    assert "tv app[1]" not in out  # STAMP_RE stripped host+tz
    assert "\x1b[" not in out
    assert FAKE_TOKEN not in out
    assert FAKE_GH not in out
    assert "[redacted]" in out

    assert "dell" in out and "TIMING (referee lock held)" in out
    assert "failed (1): perf.service" in out
    assert "timing active; journalctl skipped" in out
    assert "office" in out and "failed: 0 | no errors" in out
    assert "retro" in out and "OFFLINE (Connection timed out" in out
    assert "laptop-wsl" in out and "skipped (no systemd)" in out

    # --json output
    assert cli_main(["--config", str(cfg_file), "fleet", "err", "--since", "6h", "--lines", "25", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["since"] == "6h" and payload["lines"] == 25
    by_host = {r["host"]: r for r in payload["hosts"]}
    assert by_host["dell"]["skipped_reason"] == "timing active; journalctl skipped"
    assert by_host["dell"]["failed_units"] == ["perf.service"]
    assert by_host["dell"]["err_lines"] == []
    assert by_host["laptop-wsl"]["skipped_reason"] == "no systemd"
    assert by_host["retro"]["online"] is False
    assert FAKE_TOKEN not in json.dumps(payload) and FAKE_GH not in json.dumps(payload)


def test_err_fleet_host_filter_and_cli_validation(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[tuple[str, str | None]]] = []

    def fake_ask_fleet(cfg, hosts, script, *, limit_sec=10):
        seen.append(hosts)
        return [{"host": h[0], "online": True, "timing": None, "skipped_reason": None, "failed_units": [], "journal": ""} for h in hosts]

    monkeypatch.setattr(fleet_view, "ask_fleet", fake_ask_fleet)
    assert cli_main(["--config", str(cfg_file), "fleet", "err", "--host", "dell"]) == 0
    assert seen == [[("dell", "dell")]]
    capsys.readouterr()

    for bad_argv in (
        ["--config", str(cfg_file), "fleet", "err", "--since", "24h; id"],
        ["--config", str(cfg_file), "fleet", "err", "--lines", "201"],
        ["--config", str(cfg_file), "fleet", "err", "--lines", "0"],
        ["--config", str(cfg_file), "fleet", "err", "--host", "no-such-box"],
    ):
        assert cli_main(bad_argv) == 2
        cap = capsys.readouterr()
        assert cap.out == "" and "bag fleet err:" in cap.err


def test_remote_err_py_executes_and_respects_timing_and_no_systemd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run the actual ERR_PY script via `ask_host(None, ...)` against stand-in binaries."""
    calls_log = tmp_path / "calls.log"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    systemctl_sh = """#!/bin/sh
echo "systemctl $*" >> "$CALLS_LOG"
if [ "$1" = "--user" ]; then
  if [ "$USER_BUS" = "down" ]; then
    echo "Failed to connect to bus" >&2
    exit 1
  fi
  echo "u-bad.service loaded failed failed User unit"
  exit 0
fi
if [ "$BOOTED" = "no" ]; then
  echo "System has not been booted with systemd as init system (PID 1). Can't operate." >&2
  exit 1
fi
echo "sys-bad.service loaded failed failed System unit"
exit 0
"""
    journalctl_sh = """#!/bin/sh
echo "journalctl $*" >> "$CALLS_LOG"
echo "2026-12-25T17:40:00-05:00 box svc[9]: ERROR boom"
exit 0
"""
    for name, body in (("systemctl", systemctl_sh), ("journalctl", journalctl_sh)):
        p = bin_dir / name
        p.write_text(body, encoding="utf-8")
        p.chmod(0o755)

    monkeypatch.setenv("CALLS_LOG", str(calls_log))
    monkeypatch.setenv("BOOTED", "yes")
    monkeypatch.setenv("USER_BUS", "up")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")

    # 1) Normal host: runs systemctl (system + user) and journalctl with expected args
    lock_file = tmp_path / "referee.lock"
    lock_file.touch()
    fcfg = {"timing_locks": [str(lock_file)]}
    script = fleet_ops.fill_config(fleet_view.ERR_PY, fcfg).replace("__ASK__", repr({"since": "-24h", "lines": 40}))
    res = fleet_ops.ask_host(None, script, limit_sec=10)
    assert res["online"] is True
    assert res["timing"] is None
    assert res["skipped_reason"] is None
    assert res["failed_units"] == ["sys-bad.service", "user:u-bad.service"]
    assert "ERROR boom" in res["journal"]
    calls = calls_log.read_text(encoding="utf-8").splitlines()
    assert any("journalctl --since=-24h --priority=err --no-pager -n 40" in c for c in calls)

    # 2) Timing lock active: collects failed units, NEVER runs journalctl
    if Path("/proc/locks").exists():
        calls_log.unlink()
        with open(lock_file, "a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            res_locked = fleet_ops.ask_host(None, script, limit_sec=10)
        assert res_locked["online"] is True
        assert res_locked["timing"] == "referee lock held"
        assert res_locked["skipped_reason"] == "timing active; journalctl skipped"
        assert res_locked["failed_units"] == ["sys-bad.service", "user:u-bad.service"]
        assert res_locked["journal"] == ""
        calls_during_timing = calls_log.read_text(encoding="utf-8").splitlines()
        assert not any(c.startswith("journalctl") for c in calls_during_timing)

    # 3) WSL shim ("not been booted with systemd") -> skipped_reason="no systemd", no journalctl
    calls_log.unlink()
    monkeypatch.setenv("BOOTED", "no")
    res_wsl_shim = fleet_ops.ask_host(None, script, limit_sec=10)
    assert res_wsl_shim["skipped_reason"] == "no systemd"
    assert res_wsl_shim["failed_units"] == []
    assert not any(c.startswith("journalctl") for c in calls_log.read_text(encoding="utf-8").splitlines())

    # 4) Missing systemctl/journalctl binaries -> skipped_reason="no systemd"
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    res_no_bin = fleet_ops.ask_host(None, script, limit_sec=10)
    assert res_no_bin["online"] is True
    assert res_no_bin["skipped_reason"] == "no systemd"
    assert res_no_bin["failed_units"] == []
