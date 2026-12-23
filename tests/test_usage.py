"""Tests for the local usage counter and `bag stats`."""
from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bag_of_tricks import usage
from bag_of_tricks.cli import main as cli_main
from bag_of_tricks.config import get_cache_dir

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _no_agent_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("BAG_CALLER", "BAG_NO_STATS", "AI_AGENT", "AGENT", *(var for var, _ in usage.CALLER_ENV)):
        monkeypatch.delenv(name, raising=False)


def _rows() -> list[dict]:
    return [json.loads(ln) for ln in Path(usage._path()).read_text().splitlines()]


def test_file_is_in_the_cache_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Path(usage._path()).parent == get_cache_dir()
    monkeypatch.delenv("BAG_OF_TRICKS_CACHE_DIR")
    assert Path(usage._path()).parent == get_cache_dir()


def test_a_command_adds_one_private_line_without_its_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "privatename.py"
    src.write_text("def alpha():\n    return 'filecontent'\n" + "# pad\n" * 400)
    assert cli_main(["slice", str(src), "alpha"]) == 0
    printed = capsys.readouterr().out
    text = Path(usage._path()).read_text()
    row, = _rows()
    assert set(row) == {"t", "cmd", "by", "ms", "out", "plain", "exit"}
    assert (row["cmd"], row["exit"], row["out"]) == ("slice", 0, (len(printed) + 3) // 4)
    assert row["plain"] > 500 and abs(row["t"] - time.time()) < 60
    for word in ("privatename", "alpha", "filecontent", str(tmp_path)):
        assert word not in text
    assert os.stat(usage._path()).st_mode & 0o777 == 0o600


def test_stdout_is_restored_and_exit_code_kept(tmp_path: Path) -> None:
    before = sys.stdout
    assert cli_main(["slice", str(tmp_path / "missing.py"), "x"]) == 1
    assert sys.stdout is before
    assert _rows()[0]["exit"] == 1


@pytest.mark.parametrize("value", ["1", "true", "yes"])
def test_opt_out(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BAG_NO_STATS", value)
    assert cli_main(["tree", str(REPO / "docs")]) == 0
    assert not os.path.exists(usage._path())


def test_stats_does_not_count_itself(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["stats"]) == 0
    assert "no bag runs recorded" in capsys.readouterr().out
    assert not os.path.exists(usage._path())


@pytest.mark.parametrize("env, name", [
    ({"CLAUDECODE": "1"}, "claude"),
    ({"CLAUDECODE": "1", "GROK_AGENT": "1"}, "grok"),
    ({"CLAUDECODE": "1", "SWARM_LEAF": "1"}, "swarm"),
    ({"DEVIN_PROJECT_DIR": "/x"}, "devin"),
    ({"ANTIGRAVITY_CONVERSATION_ID": "x"}, "agy"),
    ({"AI_AGENT": "some-tool_2-1_agent"}, "some-tool"),
    ({"BAG_CALLER": 'My "Bot"\n{}', "CLAUDECODE": "1"}, "mybot"),
    ({}, "script"),
])
def test_caller(env: dict[str, str], name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(os, "isatty", lambda fd: False)
    assert usage.caller() == name


def test_file_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(usage, "MAX_BYTES", 1000)
    for _ in range(60):
        usage.record("grep", 0.01, 40, 100, 0)
    path = usage._path()
    assert os.path.getsize(path + ".1") < 1200
    assert not os.path.exists(path) or os.path.getsize(path) <= 1000
    assert usage.usage_stats()["total"]["runs"] >= 10  # the older half still counts


def test_record_never_raises_or_follows_a_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = tmp_path / "other"
    other.write_text("keep")
    os.symlink(other, usage._path())
    usage.record("grep", 0.01, 40, None, 0)
    assert other.read_text() == "keep"
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(other / "under-a-file"))
    usage.record("grep", 0.01, 40, None, 0)


def test_stats_table_json_and_filters(capsys: pytest.CaptureFixture[str]) -> None:
    now = int(time.time())

    def row(**kw: object) -> str:
        return json.dumps({"t": now, "cmd": "grep", "by": "claude", "ms": 10, "out": 100, "plain": 1000, "exit": 0, **kw})

    Path(usage._path()).write_text("\n".join([
        row(), row(ms=30), row(cmd="tree", by="grok", plain=None), row(t=now - 40 * 86400),
        row(exit=1), '{"t": 1, "cmd"', "[]", "3",
    ]) + "\n")
    assert cli_main(["stats", "--json"]) == 0
    res = json.loads(capsys.readouterr().out)
    grep, tree = res["rows"]
    assert (grep["name"], grep["runs"], grep["saved_tokens"], grep["saved_pct"]) == ("grep", 3, 1800, 90.0)
    assert (tree["runs"], tree["saved_tokens"]) == (1, None)
    assert res["total"]["runs"] == 4
    assert cli_main(["stats", "--by", "caller", "--days", "90"]) == 0
    out = capsys.readouterr().out
    assert "claude" in out and "grok" in out and out.splitlines()[-1].split()[:2] == ["total", "5"]


def test_saving_is_capped_at_what_an_agent_would_read() -> None:
    usage.record("log", 0.01, 0, 10**9, 0)
    assert _rows()[0]["plain"] == usage.PLAIN_CAP


def test_counter_loads_nothing_heavy() -> None:
    code = "import sys, os, time; a = set(sys.modules); import bag_of_tricks.usage; print(*sorted(set(sys.modules) - a))"
    res = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=30)
    assert res.stdout.split() == ["bag_of_tricks", "bag_of_tricks.usage"]


@pytest.mark.parametrize(
    ("command", "module", "worker"),
    [("csv", "csv_peek", "peek_csv"), ("outline", "outline", "outline"), ("map", "repo_map", "build_repo_map")],
)
def test_a_file_that_vanishes_after_the_read_does_not_fail_the_command(
    command: str, module: str, worker: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / ("t.csv" if command == "csv" else "t.py")
    src.write_text("a,b\n1,2\n" if command == "csv" else "def f():\n    return 1\n")
    mod = importlib.import_module(f"bag_of_tricks.{module}")
    real = getattr(mod, worker)

    def read_then_delete(*args: object, **kwargs: object) -> object:
        res = real(*args, **kwargs)
        src.unlink()
        return res

    monkeypatch.setattr(mod, worker, read_then_delete)
    argv = ["map", str(src)] if command == "map" else [command, str(src)]
    assert cli_main(argv) == 0
    assert _rows()[-1]["cmd"] == command


def test_csv_from_stdin_is_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("a,b\n" + "1,2\n" * 1000))
    assert cli_main(["csv", "-"]) == 0
    assert _rows()[-1]["plain"] == 1001
