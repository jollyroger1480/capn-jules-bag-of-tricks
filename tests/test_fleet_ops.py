"""Tests for fleet host probing over ssh, including hosts without `nice` (Windows cmd.exe / minimal POSIX)."""
from __future__ import annotations

import subprocess

import pytest

from bag_of_tricks import fleet_ops, fleet_view

WIN_ERR = (
    "'nice' is not recognized as an internal or external command,\r\n"
    "operable program or batch file.\r\n"
)
POSIX_ERR = "bash: nice: command not found\n"


def _ssh(cmd: list[str], *, code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, code, out, err)


def test_missing_nice_detects_windows_and_posix_stderr() -> None:
    assert fleet_ops.missing_nice(WIN_ERR) == "windows"
    assert fleet_ops.missing_nice("'nice' is not recognized as the name of a cmdlet") == "windows"
    assert fleet_ops.missing_nice(POSIX_ERR) == "posix"
    assert fleet_ops.missing_nice("sh: 1: nice: not found\n") == "posix"
    assert fleet_ops.missing_nice("ssh: connect to host laptop port 22: No route to host") is None
    assert fleet_ops.missing_nice(None) is None


def test_windows_host_is_marked_non_posix_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return _ssh(cmd, code=1, err=WIN_ERR)

    monkeypatch.setattr(fleet_ops.subprocess, "run", fake_run)
    row = fleet_ops.ask_host("winbox", "print(1)", limit_sec=5)

    assert row["online"] is False
    assert row["reachable"] is True
    assert row["non_posix"] is True
    assert "windows host" in row["error"]
    assert "not recognized" not in row["error"]
    assert len(calls) == 1
    assert calls[0][-6:] == ["nice", "-n", "19", "python3", "-I", "-"]


def test_posix_host_without_nice_retries_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        if "nice" in cmd:
            return _ssh(cmd, code=127, err=POSIX_ERR)
        return _ssh(cmd, code=0, out='{"online": true, "cpus": 4, "mem_avail_mb": 2048}\n')

    monkeypatch.setattr(fleet_ops.subprocess, "run", fake_run)
    row = fleet_ops.ask_host("minimal", "print(1)", limit_sec=5)

    assert row["online"] is True and row["cpus"] == 4
    assert len(calls) == 2
    assert "nice" in calls[0]
    assert "nice" not in calls[1]
    assert calls[1][-3:] == ["python3", "-I", "-"]


def test_linux_host_still_runs_with_nice_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(list(cmd))
        return _ssh(cmd, code=0, out='{"online": true, "cpus": 8}\n')

    monkeypatch.setattr(fleet_ops.subprocess, "run", fake_run)
    row = fleet_ops.ask_host("node-b", "print(1)", connect_sec=3, limit_sec=5)

    assert row["online"] is True and row["cpus"] == 8
    assert len(calls) == 1
    assert calls[0] == [
        "ssh", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes", "--", "node-b",
        "nice", "-n", "19", "python3", "-I", "-",
    ]


def test_ask_fleet_carries_windows_host_state_into_rows_and_render(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        target = cmd[cmd.index("--") + 1] if "--" in cmd else None
        if target == "winbox":
            return _ssh(cmd, code=1, err=WIN_ERR)
        return _ssh(cmd, code=0, out='{"online": true, "cpus": 4, "load1": 0.5, "mem_avail_mb": 4096, "mem_total_mb": 8192, "root_disk_pct": 40}\n')

    monkeypatch.setattr(fleet_ops.subprocess, "run", fake_run)
    cfg = {"locations": {"local_host": "node-a", "ssh_hosts": [{"name": "winbox", "ssh_target": "winbox"}]}}
    rows = fleet_ops.ask_fleet(cfg, fleet_ops.fleet_hosts(cfg), "print(1)", limit_sec=5)
    by_host = {r["host"]: r for r in rows}

    assert by_host["node-a"]["online"] is True
    assert by_host["winbox"]["online"] is False
    assert by_host["winbox"]["reachable"] is True
    assert by_host["winbox"]["non_posix"] is True
    assert "non-POSIX host" in fleet_view.render_status(rows)
    assert "non-POSIX host" in fleet_view.render_err({"since": "24h", "lines": 40, "hosts": [
        {"host": "winbox", "online": False, "reachable": True, "non_posix": True,
         "error": "windows host: nice not supported", "timing": None, "skipped_reason": None,
         "failed_units": [], "err_lines": []}
    ]})
