"""`bag fleet status` warnings and `bag fleet diff`, with other hosts played by folders here."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bag_of_tricks import fleet_ops, fleet_view

ROW = {"host": "a", "online": True, "load1": 1.0, "cpus": 4, "mem_total_mb": 8000, "mem_avail_mb": 4000,
       "swap_total_mb": 1000, "swap_free_mb": 900, "root_disk_pct": 50.0, "data_disk_pct": None}


def _cfg(*hosts: str) -> dict:
    return {"locations": {"local_host": "here", "ssh_hosts": [{"name": h, "ssh_target": h} for h in hosts]},
            "fleet": {"status_hosts": ["spare"]}}


def test_status_flags_what_needs_a_look() -> None:
    assert fleet_view.warnings_of({**ROW, "links": {"eth0": 1000, "wlan0": "wifi", "usb0": None}, "disks": {"/": 50}}) == []
    bad = {**ROW, "links": {"eth0": 100}, "disks": {"/srv": 95.0}, "cpu_temp_c": 91, "failed_units": ["user:x.service"],
           "mem_avail_mb": 100, "swap_free_mb": 0}
    text = fleet_view.render_status([
        bad, {"host": "win", "online": False, "reachable": True, "error": "no nice"}, {"host": "off", "online": False}])
    for part in ("eth0 runs at 100 Mb/s", "disk /srv 95% full", "CPU at 91C", "failed: user:x.service",
                 "RAM nearly full", "swap 100% used", "win  ssh works, no probe (no nice)", "off  OFFLINE"):
        assert part in text


def test_only_status_asks_the_spare_hosts() -> None:
    cfg = _cfg("box")
    assert fleet_ops.fleet_hosts(cfg) == [("here", None), ("box", "box")]
    assert fleet_ops.fleet_hosts(cfg, extra=True)[-1] == ("spare", "spare")


def test_health_probe_runs_here() -> None:
    row = fleet_ops.ask_host(None, fleet_ops.fill_config(fleet_ops.PROBE_TEMPLATE, {}, health=True), limit_sec=20)
    assert row["online"] and row["mem_avail_mb"] > 0
    assert {"disks", "links", "failed_units", "cpu_temp_c", "swap_free_mb"} <= row.keys()


def test_silent_host_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "no answer" in fleet_ops.ask_host(None, "import time; time.sleep(30)", limit_sec=0.3)["error"]


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`ssh NAME ...` runs the script here with HOME=<tmp>/NAME; a host without a folder is offline."""
    real = subprocess.run

    def fake(cmd, **kw):
        if cmd[0] != "ssh":
            return real(cmd, **kw)
        home = tmp_path / cmd[cmd.index("--") + 1]
        if not home.is_dir():
            return subprocess.CompletedProcess(cmd, 255, "", "ssh: No route to host")
        return real([sys.executable, "-I", "-"], env={**os.environ, "HOME": str(home)}, **kw)
    monkeypatch.setattr(fleet_ops.subprocess, "run", fake)
    monkeypatch.setenv("HOME", str(tmp_path / "here"))
    for host in ("here", "twin", "old", "older"):
        d = tmp_path / host / "tool"
        (d / "__pycache__").mkdir(parents=True)
        (d / "__pycache__" / "x.pyc").write_text(host)
        (d / ".env").write_text(host)
        (d / "a.py").write_text("v1" if host.startswith("old") else "v2")
        (d / ("gone.py" if host.startswith("old") else "new.py")).write_text("same")
    (tmp_path / "bare").mkdir()
    return tmp_path


def test_diff(homes: Path) -> None:
    res = fleet_view.diff_fleet("~/tool", _cfg("twin", "old", "older", "bare"))
    assert {r["host"]: r["state"] for r in res["hosts"]} == {
        "twin": "same", "old": "differs", "older": "differs", "bare": "missing", "spare": "not checked"}
    assert res["same"] is False and res["secret_skipped"] == 1
    old = res["hosts"][1]
    assert (old["differ"], old["missing"], old["extra"]) == (["a.py"], ["new.py"], ["gone.py"])
    text = fleet_view.render_diff(res)
    assert "DIFFERS on old, older: 1 changed, 1 missing, 1 extra" in text  # equal copies share one entry
    assert "MISSING on bare" in text and "No route to host" in text

    assert fleet_view.diff_fleet(str(homes / "here" / "tool" / "a.py"), _cfg("twin"), hosts=["twin"])["same"] is True
    for bad in ("~/tool/.env", "~/nothing"):
        with pytest.raises(ValueError):
            fleet_view.diff_fleet(bad, _cfg("twin"))
    with pytest.raises(ValueError, match="unknown host"):
        fleet_view.diff_fleet("~/tool", _cfg("twin"), hosts=["typo"])


def test_diff_stays_small_during_timing(homes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fleet_view, "TIMING_MAX_BYTES", 3)
    monkeypatch.setattr(fleet_view, "HASH_PY", fleet_view.HASH_PY.replace("timing = _timing_reason(FLEET_CFG)",
                        "timing = 'lock held' if '/twin' in os.environ['HOME'] else None"))
    row = fleet_view.diff_fleet("~/tool", _cfg("twin"), hosts=["twin"])["hosts"][0]
    assert row["state"] == "not checked" and "lock held" in row["why"]
