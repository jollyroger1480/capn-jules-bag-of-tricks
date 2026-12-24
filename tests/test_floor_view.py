"""`bag floor`: one page from a floor folder, without writing to it."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from bag_of_tricks import floor_view
from bag_of_tricks.cli import main as cli_main


@pytest.fixture
def floor(tmp_path: Path) -> Path:
    root = tmp_path / "floor"
    base = root / "alpha" / "wt" / "base"
    base.mkdir(parents=True)
    for args in (["init", "-q", "-b", "floor"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "faster parse"]):
        subprocess.run(["git", "-C", str(base), *args], check=True, capture_output=True)
    now = time.time()
    rows = [{"verdict": "accept", "id": "h1", "reason": "x1.02", "epoch": now - 7200},
            {"verdict": "reject", "id": "h2", "reason": "tests\nfailed", "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 600))},
            {"verdict": "attempt", "id": "h3"}]
    (root / "alpha" / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"cut')
    for folder, name, text in (("queue", "h4.claim.json", "{}"), ("queue", "h4.patch", ""),
                               ("board", "a.json", '{"state": "open"}'), ("board", "b.json", "broken")):
        (root / "alpha" / folder).mkdir(exist_ok=True)
        (root / "alpha" / folder / name).write_text(text)
    (root / "alpha" / "submit-gate.log").write_text("one\nsubmit-gate: alpha: passed\n")
    (root / "beta").mkdir()
    (root / "beta" / "ledger.jsonl").write_text("")
    (root / "referee-order").write_text("# note\nbeta alpha\n")
    (root / "floor-sync.json").write_text(json.dumps({
        "box/alpha": {"result": "failed", "at": now - 60, "detail": "local edits"}, "box/beta": {"result": "current"}}))
    return root


def test_summary_and_no_writes(floor: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def files() -> dict[str, int]:
        return {str(p): p.stat().st_mtime_ns for p in floor.rglob("*")}
    before = files()
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"floor": {"root": str(floor)}}))
    assert cli_main(["--config", str(cfg), "floor"]) == 0
    out = capsys.readouterr().out
    assert files() == before
    assert out.index("\nbeta:") < out.index("\nalpha:")  # the referee's order
    assert "faster parse" in out and "queue 1 | cards: 1 open" in out
    assert out.index("10m reject: h2 tests failed") < out.index("2h accept: h1 x1.02")
    assert "h3" not in out
    assert "Copy box/alpha: failed 1m ago, local edits" in out and "box/beta" not in out
    assert "submit-gate: alpha: passed" in out
    assert cli_main(["--config", str(cfg), "floor", "nope"]) == 2
    cfg.write_text("{}")
    assert cli_main(["--config", str(cfg), "floor"]) == 2


def test_last_verdicts_across_read_steps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(floor_view, "READ_STEP", 7)
    path = tmp_path / "l.jsonl"
    path.write_text("".join(json.dumps({"verdict": "accept", "id": i}) + "\n" for i in range(9)))
    assert [r["id"] for r in floor_view.last_verdicts(path, 20)] == list(range(8, -1, -1))
