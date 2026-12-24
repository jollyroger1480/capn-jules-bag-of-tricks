"""Tests for `bag run`: compact output, log retention, timeout and CLI hooks."""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bag_of_tricks import run_compact as rc


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    rc.cli_args(p)
    return p


def test_success_short_output_and_log_files(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    res = rc.run_compact([sys.executable, "-c", "print('hello')"], log_dir=logs)
    assert res["exit"] == 0 and res["timed_out"] is False
    assert res["text"].startswith("# exit 0 in ")
    assert f"{res['lines']} lines -> {res['log_path']}" in res["text"]
    assert "hello" in res["text"]
    log = Path(res["log_path"])
    assert log.is_file()
    assert log.stat().st_mode & 0o777 == 0o600
    assert logs.stat().st_mode & 0o777 == 0o700
    assert log.read_text(encoding="utf-8") == "hello\n"


def test_failure_keeps_error_window_and_exit_code(tmp_path: Path) -> None:
    code = "print('starting')\nraise ValueError('boom')\n"
    res = rc.run_compact([sys.executable, "-c", code], tail=3, log_dir=tmp_path / "logs")
    assert res["exit"] == 1
    assert res["text"].startswith("# exit 1 in ")
    assert "ValueError: boom" in res["text"]


def test_timeout_kills_process_group_and_cli_returns_124(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "cache"))
    started = time.monotonic()
    res = rc.run_compact(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        timeout=0.4,
        log_dir=tmp_path / "logs",
    )
    assert res["timed_out"] is True
    assert res["exit"] == "timeout"
    assert time.monotonic() - started < 10

    args = _parser().parse_args([
        "--timeout", "0.4", "--", sys.executable, "-c", "import time; time.sleep(30)",
    ])
    assert rc.cli_run(args) == 124
    out = capsys.readouterr().out
    assert "exit timeout" in out


def test_long_output_capped_with_note_and_summaries_kept(tmp_path: Path) -> None:
    lines = [f"print('line {i}')" for i in range(500)]
    code = "\n".join(lines) + "\nprint('7 passed in 0.10s')"
    res = rc.run_compact([sys.executable, "-c", code], tail=5, max_chars=300, log_dir=tmp_path / "logs")
    assert len(res["text"]) <= 300
    assert "lines cut, full log:" in res["text"]
    assert "7 passed" in res["text"]
    assert res["truncated_lines"] >= 1


def test_summary_lines_included_on_success(tmp_path: Path) -> None:
    code = "\n".join([f"print('noise {i}')" for i in range(80)]) + "\nprint('test result: ok. 4 passed; 0 failed')"
    res = rc.run_compact([sys.executable, "-c", code], tail=2, max_chars=2000, log_dir=tmp_path / "logs")
    assert "test result: ok. 4 passed; 0 failed" in res["text"]


def test_log_dir_keeps_only_newest_30(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    for i in range(35):
        stale = logs / f"run-old-{i}.log"
        stale.write_text("x", encoding="utf-8")
        os.utime(stale, (1000 + i, 1000 + i))
    (logs / "notes.txt").write_text("mine", encoding="utf-8")
    res = rc.run_compact([sys.executable, "-c", "print(1)"], log_dir=logs)
    assert len(list(logs.glob("run-*.log"))) == 30
    assert Path(res["log_path"]).is_file()
    assert (logs / "notes.txt").is_file()  # only our own logs are pruned


def test_cli_json_and_error_paths(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "cache"))
    args = _parser().parse_args(["--json", "--", sys.executable, "-c", "print('x')"])
    assert rc.cli_run(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["exit"] == 0 and "text" not in payload
    assert Path(payload["log_path"]).is_file()

    assert rc.cli_run(_parser().parse_args([])) == 2
    assert "no command" in capsys.readouterr().err

    assert rc.cli_run(_parser().parse_args(["--", "/definitely/not/a/binary"])) == 2
    assert "bag run:" in capsys.readouterr().err


FAKE = "ghp_" + "a1B2" * 9


def _py(code: str, logs: Path, **kw):
    return rc.run_compact([sys.executable, "-c", code], log_dir=logs, **kw)


def _gone(pid: int) -> bool:
    for _ in range(50):
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except OSError:
            return True
        if state == "Z":
            return True
        time.sleep(0.05)
    return False


def test_secret_is_masked_in_output_log_and_json(tmp_path: Path) -> None:
    res = _py(f"print('token {FAKE}'); print('x' * 295 + ' {FAKE}'); print('ghp_\\x1b[1m' + '{FAKE[4:]}')", tmp_path / "l")
    assert FAKE not in json.dumps(res)
    assert FAKE not in Path(res["log_path"]).read_text(encoding="utf-8")
    assert Path(res["log_path"]).stat().st_mode & 0o777 == 0o600


def test_default_log_dir_follows_the_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "later"))
    res = rc.run_compact([sys.executable, "-c", "print(1)"])
    assert Path(res["log_path"]).parent == tmp_path / "later" / "runs"


def test_ruled_pytest_summary_is_not_noise(tmp_path: Path) -> None:
    code = "print('=' * 20 + ' 5 passed in 1s ' + '=' * 20); print('.' * 60 + ' [100%]'); print('=' * 40)"
    res = _py(code, tmp_path / "l")
    assert "5 passed in 1s" in res["output"]
    assert res["output"].count("=") == 40 and "...." not in res["output"]


def test_background_child_does_not_hold_the_run(tmp_path: Path) -> None:
    started = time.monotonic()
    res = rc.run_compact(["sh", "-c", "sleep 5 & echo hi"], log_dir=tmp_path / "l", timeout=4)
    assert res["exit"] == 0 and "hi" in res["output"]
    assert time.monotonic() - started < 3


def test_timeout_kills_grandchildren(tmp_path: Path) -> None:
    res = rc.run_compact(["sh", "-c", "sleep 60 & echo $!; wait"], log_dir=tmp_path / "l", timeout=0.5)
    assert res["timed_out"]
    assert _gone(int(res["output"].split()[0]))


def test_sigterm_to_bag_ends_the_command(tmp_path: Path) -> None:
    repo = Path(__file__).resolve().parents[1]
    pid_file = tmp_path / "pid"
    env = {**os.environ, "BAG_OF_TRICKS_CACHE_DIR": str(tmp_path / "c")}
    proc = subprocess.Popen(
        [sys.executable, str(repo / "bin" / "bag"), "run", "--", "sh", "-c", f"echo $$ > {pid_file}; sleep 60"], env=env,
    )
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 143
    assert _gone(int(pid_file.read_text()))


def test_error_in_the_middle_survives_the_cap(tmp_path: Path) -> None:
    code = (
        "for i in range(400): print('step', i, 'x' * 40)\n"
        "print('ERROR: the real cause')\n"
        "for i in range(400): print('more', i, 'x' * 40)\n"
        "raise SystemExit(1)"
    )
    res = _py(code, tmp_path / "l", max_chars=900)
    assert "ERROR: the real cause" in res["text"] and "more 399" in res["text"]
    assert len(res["text"]) <= 900
    # Omitted counts plus shown lines add up to the whole output.
    body = [ln for ln in res["output"].splitlines() if "cut, full log" not in ln]
    gaps = sum(int(ln.split("(")[1].split()[0]) for ln in body if ln.endswith("omitted) ..."))
    assert gaps + sum(1 for ln in body if not ln.endswith("omitted) ...")) == 801


def test_long_line_is_clipped_and_signal_named(tmp_path: Path) -> None:
    res = _py("print('y' * 5000)", tmp_path / "l")
    assert "(+4700 chars)" in res["output"] and len(res["text"]) < 700
    res = _py("import os; os.kill(os.getpid(), 9)", tmp_path / "l")
    assert res["exit"] == 137 and "SIGKILL" in res["text"]


def test_huge_log_says_what_was_not_done(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(rc, "MAX_REDACT_BYTES", 5000)
    monkeypatch.setattr(rc, "HEAD_BYTES", 1000)
    monkeypatch.setattr(rc, "TAIL_BYTES", 1000)
    res = _py("for i in range(3000): print('row', i)", tmp_path / "l")
    assert res["lines"] == 3000 and res["log_redacted"] is False
    assert "NOT redacted" in res["text"] and "row 2999" in res["text"]
    assert Path(res["log_path"]).stat().st_mode & 0o777 == 0o600


def test_bad_timeout_rejected(tmp_path: Path) -> None:
    for bad in (0, -1, float("nan")):
        with pytest.raises(ValueError):
            _py("print(1)", tmp_path / "l", timeout=bad)


def test_unread_middle_of_a_huge_log_is_stated(tmp_path: Path) -> None:
    code = "import sys; sys.stdout.write(''.join(f'{i}\\n' for i in range(1500000)))"
    res = rc.run_compact([sys.executable, "-c", code], log_dir=tmp_path)
    assert res["lines"] == 1_500_000 and not res["log_redacted"]
    assert "in the middle not examined]" in res["output"] and "1499999" in res["output"]


# --- bag run --test ----------------------------------------------------------------

def test_run_test_uses_the_repos_own_command(tmp_path: Path, monkeypatch, capsys) -> None:
    from bag_of_tricks.cli import main as cli_main

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").touch()
    (tmp_path / "sub").mkdir()
    (tmp_path / "Makefile").write_text("test:\n\t@echo ran in $(CURDIR) with $(MORE)\n")
    monkeypatch.chdir(tmp_path / "sub")
    assert cli_main(["run", "--test", "--", "MORE=extra"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# test: make test MORE=extra\n# exit 0 in ")
    assert f"ran in {tmp_path} with extra" in out


def test_run_test_without_a_known_command(tmp_path: Path, monkeypatch, capsys) -> None:
    from bag_of_tricks.cli import main as cli_main

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").touch()
    (tmp_path / "Makefile").write_text("build:\n\ttouch built\n")
    monkeypatch.chdir(tmp_path)
    assert cli_main(["run", "--test"]) == 2
    assert "no test command found" in capsys.readouterr().err
    assert not (tmp_path / "built").exists()
