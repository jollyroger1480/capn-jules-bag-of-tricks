"""`bag wait`: processes, units, and log lines, always with a time limit."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from bag_of_tricks import wait_for
from bag_of_tricks.cli import main as cli_main

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
SLEEP = "import sys, time; time.sleep(float(sys.argv[1]))"


@pytest.fixture
def job():
    procs: list[subprocess.Popen] = []

    def start(seconds: float, mark: str = "job") -> subprocess.Popen:
        procs.append(subprocess.Popen([sys.executable, "-c", SLEEP, str(seconds), mark]))
        return procs[-1]
    yield start
    for p in procs:
        p.kill()
        p.wait()


def test_pid_ends_or_time_is_up(job, capsys: pytest.CaptureFixture[str]) -> None:
    # The child stays a zombie until the test reaps it: that is "ended" too.
    assert cli_main(["wait", "pid", str(job(0.2).pid), "-t", "10"]) == 0
    assert "ended" in capsys.readouterr().out
    assert cli_main(["wait", "pid", str(job(30).pid), "-t", "0.2"]) == 124
    assert "TIME IS UP" in capsys.readouterr().out


def test_pid_without_pidfd(job, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(wait_for.os, "pidfd_open", raising=False)
    assert wait_for.wait_pids([job(0.2).pid], time.monotonic() + 10, 0.05) == []
    slow = job(30).pid
    assert wait_for.wait_pids([slow], time.monotonic() + 0.2, 0.05) == [slow]


def test_cmd_does_not_match_the_shell_that_asks(job) -> None:
    mark = f"bag-wait-mark-{os.getpid()}"
    root = Path(__file__).resolve().parents[1]
    bag = f"{sys.executable} -m bag_of_tricks wait cmd {mark} -t 10"
    alone = subprocess.run(["bash", "-c", f"{bag}; echo rc=$?"], cwd=root, capture_output=True, text=True, timeout=30)
    assert "rc=1" in alone.stdout and "no process matches" in alone.stdout
    pid = job(0.8, mark).pid
    assert wait_for.matching(mark) == [pid]
    assert cli_main(["wait", "cmd", mark, "-t", "10"]) == 0


def test_log_counts_new_lines_only(tmp_path: Path) -> None:
    log = tmp_path / "x.log"
    log.write_text("DONE old\n")

    def wait(limit: float, **kw) -> str | None:
        return wait_for.wait_log(log, "DONE", time.monotonic() + limit, 0.02, **kw)
    assert wait(0.1) is None
    assert wait(0.1, from_start=True) == "DONE old"
    threading.Timer(0.15, lambda: log.open("a").write("DONE new")).start()  # no newline yet
    assert wait(5) == "DONE new"


def test_log_that_appears_later_or_is_rotated(tmp_path: Path) -> None:
    log = tmp_path / "late.log"
    threading.Timer(0.15, lambda: log.write_text("DONE late\n")).start()
    assert wait_for.wait_log(log, "DONE", time.monotonic() + 5, 0.02) == "DONE late"

    def rotate() -> None:
        log.rename(tmp_path / "late.log.1")
        log.write_text("DONE\n")
    threading.Timer(0.15, rotate).start()
    assert wait_for.wait_log(log, "^DONE$", time.monotonic() + 5, 0.02) == "DONE"


@pytest.mark.parametrize(("states", "active", "code"), [
    (["active", "inactive"], False, 0),
    (["activating", "failed"], False, 1),
    (["activating", "active"], True, 0),
    (["active"] * 50, False, 124),
    (["active", None], False, 0),
    ([None, None], False, 2),
])
def test_unit(states: list, active: bool, code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    left = iter(states)

    def state(unit: str, scope: str) -> dict[str, str]:
        now = next(left)
        return {"LoadState": "loaded" if now else "not-found", "ActiveState": now or "inactive",
                "Result": "exit-code" if now == "failed" else "success"}
    monkeypatch.setattr(wait_for, "_unit_state", state)
    assert wait_for.wait_unit("x", time.monotonic() + 0.3, 0.05, until_active=active)[0] == code


@pytest.mark.parametrize("argv", [["pid", "x"], ["log", "onlyfile"], ["log", "f", "("], ["unit", "a", "b"]])
def test_bad_requests_exit_2(argv: list[str]) -> None:
    assert cli_main(["wait", *argv, "-t", "0.1"]) == 2
