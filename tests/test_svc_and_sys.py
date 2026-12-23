"""Tests for `bag svc` (with stand-in systemctl and journalctl) and `bag sys`."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bag_of_tricks import box_facts, svc_status
from bag_of_tricks.cli import main as cli_main

TOKEN = "sk-" + "a1b2" * 10
SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$CALLS"
case "$*" in
  *list-units*--state=failed*) [ "$1" = --user ] && echo "bad.service loaded failed failed Bad thing"; exit 0 ;;
  "--user show "*web*) printf 'Id=web.service\\nDescription=Web %s\\nLoadState=loaded\\nActiveState=failed\\nSubState=failed\\nUnitFileState=enabled\\nResult=exit-code\\nExecMainStatus=3\\nMainPID=0\\nNRestarts=4\\nMemoryCurrent=18446744073709551615\\nInactiveEnterTimestamp=Mon\\n' "$TOKEN" ;;
  "--system show "*cron*) printf 'Id=cron.service\\nDescription=cron.service\\nLoadState=loaded\\nActiveState=active\\nSubState=running\\nMainPID=7\\nMemoryCurrent=5000000\\n' ;;
  *) printf 'Id=x\\nLoadState=not-found\\n' ;;
esac
"""
JOURNALCTL = """#!/bin/sh
echo "journalctl $*" >> "$CALLS"
i=0; while [ $i -lt 60 ]; do echo "2026-12-23T10:00:00-05:00 myhost app[1]: tick $i"; i=$((i+1)); done
case "$*" in *web*) echo "2026-12-23T10:00:01-05:00 myhost app[1]: ERROR no route, key $TOKEN" ;; esac
"""


@pytest.fixture
def calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, body in (("systemctl", SYSTEMCTL), ("journalctl", JOURNALCTL)):
        (folder / name).write_text(body)
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    monkeypatch.setenv("CALLS", str(tmp_path / "calls"))
    monkeypatch.setenv("TOKEN", TOKEN)
    return tmp_path / "calls"


def test_failed_user_unit(calls: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["svc", "web"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "web.service [user] failed (failed) since Mon"
    assert "enabled, result exit-code, exit status 3, 4 restarts" in out
    assert "# last 61 log lines, 1 error lines" in out
    assert "2026-12-23T10:00:01 app[1]: ERROR no route" in out and "myhost" not in out
    assert TOKEN not in out and len(lines) < 12 and " MB" not in out


def test_healthy_system_unit_shows_only_the_newest_lines(calls: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["svc", "cron", "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert (res["unit"], res["scope"], res["error_lines"]) == ("cron.service", "system", 0)
    assert res["log"].splitlines()[-1].endswith("tick 59") and len(res["log"].splitlines()) == 10


def test_only_read_commands_run(calls: Path) -> None:
    for argv in (["svc", "web"], ["svc", "cron"], ["svc"]):
        cli_main(argv)
    for line in calls.read_text().splitlines():
        assert line.split()[0] == "journalctl" or line.split()[2] in ("show", "list-units"), line


def test_unknown_unit_and_bad_names(calls: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["svc", "nosuch"]) == 1
    assert cli_main(["svc", "web", "--system"]) == 1
    calls.unlink()
    for name in ("-Hhost", "a b", "x;y", "*", ""):
        with pytest.raises(ValueError):
            svc_status.unit_status(name)
    assert not calls.exists()


def test_failed_list(calls: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["svc"]) == 0
    assert capsys.readouterr().out == "# 1 failed unit\nbad.service [user] Bad thing\n"


def test_no_systemd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert cli_main(["svc", "web"]) == 2
    assert "systemctl is not installed" in capsys.readouterr().err


def test_sys_reads_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cpu = "".join(f"model name\t: Test  CPU\nphysical id\t: 0\ncore id\t: {i // 2}\nflags\t: sse4_2 avx avx2\n\n" for i in range(4))
    (tmp_path / "cpuinfo").write_text(cpu)
    (tmp_path / "meminfo").write_text("MemTotal: 2048000 kB\nMemAvailable: 1024000 kB\nSwapTotal: 1024000 kB\nSwapFree: 512000 kB\n")
    (tmp_path / "mounts").write_text("/dev/root / ext4 rw 0 0\n/dev/root /again ext4 rw 0 0\nserver:/x /net nfs rw 0 0\n")
    (tmp_path / "uptime").write_text("7200.0 1.0\n")
    monkeypatch.setattr(box_facts, "PROC", tmp_path)
    monkeypatch.setattr(box_facts, "probe_gpus", lambda: [{"vendor": "amd", "name": "card0", "busy_pct": 5, "vram_used_mb": 1000, "vram_total_mb": 8000}])
    res = box_facts.box_facts()
    assert res["cpu"]["model"] == "Test CPU" and res["cpu"]["cores"] == 2 and res["cpu"]["simd"] == "avx2"
    assert res["memory"] == {"ram_mb": 2000, "ram_free_mb": 1000, "swap_mb": 1000, "swap_used_mb": 500}
    assert [d["mount"] for d in res["disks"]] == ["/"]
    assert "RAM   1,000 of 2,000 MB free, swap 500 of 1,000 MB used" in res["text"]
    assert "GPU   [amd] card0: 5% busy, VRAM 1,000 of 8,000 MB used" in res["text"]


def test_sys_without_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(box_facts, "PROC", tmp_path / "none")
    assert cli_main(["sys"]) == 0
    assert capsys.readouterr().out.count("\n") >= 3
    assert cli_main(["sys", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["memory"] == {}
