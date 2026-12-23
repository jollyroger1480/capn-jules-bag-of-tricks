"""Tests for the advice given before a wasteful shell command."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from bag_of_tricks import cli
from bag_of_tricks.agent_hint import hint, hook_command

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "hooks" / "agent-hint.sh"


@pytest.fixture
def work(tmp_path: Path) -> Path:
    (tmp_path / "sub").mkdir()
    for name, size in {
        "big.py": 20_000, "small.py": 300, "big.json": 9_000, "small.json": 100, "t.csv": 9_000, "b.log": 9_000,
        "my file.py": 20_000, "sub/deep.py": 20_000,
    }.items():
        (tmp_path / name).write_text("x" * size)
    return tmp_path


@pytest.mark.parametrize("command, says", [
    ("find . -name '*.py'", "bag find"),
    ("find / -maxdepth 6 -name x 2>/dev/null", "bag find"),
    ("ls -laR src", "bag tree src"),
    ("tree", "bag tree"),
    ("grep -rn foo .", "bag grep"),
    ("grep --recursive foo src", "bag grep"),
    ("rg foo", "bag grep"),
    ("cat big.py", "bag outline big.py"),
    ("cat small.py big.py", "bag outline big.py"),
    ("cat 'my file.py'", "bag outline 'my file.py'"),
    ("cd sub && cat deep.py", "bag outline deep.py"),
    ("cat big.json", "bag json big.json"),
    ("cat t.csv", "bag csv t.csv"),
    ("cat b.log", "bag log b.log"),
    ("tail -n 500 b.log", "bag log b.log"),
    ("head -400 big.py", "bag outline big.py"),
    ("git diff", "bag diff`"),
    ("git -C sub diff --cached", "bag diff --staged"),
    ("git diff HEAD~3", "bag diff`"),
    ("journalctl --user -u web.service -n 500", "bag svc web.service"),
    ("journalctl -b", "| bag log"),
    ("docker logs web 2>&1", "| bag log"),
    ("systemctl --user status web", "bag svc web"),
    ("systemctl --failed", "bag svc`"),
    ("python3 -m pytest tests -q", "bag run --"),
    ("cargo build --release", "bag run --"),
    ("npm test", "bag run --"),
    ("FOO=1 timeout 60 make all", "bag run --"),
    ("ss -tlnp", "bag ports"),
    ("free -h; df -h", "bag sys"),
    ("echo start\ncat big.py", "bag outline"),
    ("sudo cat big.py", "bag outline"),
    ("cat big.py 2>&1", "bag outline"),
    ("timeout -k 5 60 cat big.py", "bag outline"),
    ("(cd sub; cat deep.py)", "bag outline deep.py"),
    ("if true; then cat big.py; fi", "bag outline"),
    ("find . \\( -name a -o -name b \\)", "bag find"),
    ("python3 -m pytest $(ls tests) -q", "bag run --"),
    ("echo x | wc -l; cat big.py", "bag outline"),
])
def test_advises(command: str, says: str, work: Path) -> None:
    line = hint(command, str(work))
    assert line and line.startswith("bag hint: ") and says in line and "\n" not in line


@pytest.mark.parametrize("command", [
    "", "echo hi", "cat small.py", "cat small.json", "cat missing.py", "cat sub", "ls -la", "tree -L 2",
    "cat big.py | grep x", "cat big.py > copy.py", "cat big.py >> copy.py", "grep -rn foo . | head -5",
    "x=$(cat big.py)", "for f in $(find . -name x); do echo $f; done",
    "find . \\( -name a -o -name b \\) | head", "find . '(' -name a ')' | head",
    "(dmesg || journalctl -k) | tail -5", "(cat big.py) > copy.py", "{ cat big.py; } | head", "{ cat big.py; } > copy.py",
    "for i in 1 2; do cat big.py; done | head", "while true; do cat big.py; done > copy.py",
    "for tree in a b; do echo $tree; done", "ls | rg foo", "python3 -m pytest $(ls tests) -q | tail -3", "diff <(cat big.py) <(cat t.csv)", "cat big.py &> copy.py",
    "echo $(for i in 1; do cat big.py; done)", 'echo "$(cat big.py)"', "grep -rn foo a b c", "grep -rn foo logs/*.toml",
    "journalctl --disk-usage", "case x in x) echo hi ;; esac", "f() { echo hi; }",
    "head -n 20 big.py", "tail -f b.log", "tail -50 b.log",
    "grep foo big.py", "grep -rl foo .", "grep -rc foo .", "rg -l foo", "rg --files", "rg foo big.py", "rg -m 5 foo",
    "find . -maxdepth 1 -name x", "find . -name '*.tmp' -delete", "find . -exec wc -l {} +",
    "git diff --stat", "git diff --name-only", "git diff -- big.py", "git diff big.py", "git status", "git log -3",
    "journalctl -u web -n 20", "journalctl -fu web", "systemctl restart web", "docker ps",
    "cargo --version", "npm install", "python3 script.py", "pytest --version", "free -h",
    "cat > notes.md <<'EOF'\ncat big.py\ngrep -r x .\nEOF", "echo 'cat big.py'", "echo 'unbalanced", "bag log b.log",
    "cat " + "x" * 30_000,
])
def test_stays_silent(command: str, work: Path) -> None:
    assert hint(command, str(work)) is None


def test_home_paths_stay_usable(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(work))
    assert "`bag outline ~/big.py`" in (hint("cat ~/big.py", "/") or "")
    assert "`bag outline ~/'my file.py'`" in (hint("cat ~/'my file.py'", "/") or "")


def test_long_or_odd_names_are_not_repeated(work: Path) -> None:
    name = "a\x1b[31m.py"
    (work / name).write_text("x" * 20_000)
    line = hint(f"cat '{name}'", str(work))
    assert line and "\x1b" not in line and "<file>" in line


def _hook(stdin: str, *argv: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(SCRIPT), *argv], input=stdin, cwd=cwd, capture_output=True, text=True, timeout=30)


def test_hook_answers_with_context_and_no_decision(work: Path) -> None:
    event = {"tool_name": "Bash", "tool_input": {"command": 'echo "a\\n"; cat big.py'}, "cwd": str(work)}
    res = _hook(json.dumps(event), cwd=REPO)
    out = json.loads(res.stdout)
    assert res.returncode == 0 and list(out) == ["hookSpecificOutput"]
    assert set(out["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert "bag outline big.py" in out["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize("stdin", [
    "", "not json", "[]", '{"tool_input": {"command": "echo hi"}}', '{"tool_input": {"command": "cat small.py"}}',
    '{"tool_input": "cat x"}', '{"tool_input": {"command": 5}, "x": "cat"}', '{"command": "cat',
])
def test_hook_is_silent_and_never_fails(stdin: str, work: Path) -> None:
    res = _hook(stdin, cwd=work)
    assert (res.returncode, res.stdout, res.stderr) == (0, "", "")


def test_script_with_an_argument_and_through_a_link(work: Path) -> None:
    assert _hook("", "cat big.py", cwd=work).stdout.startswith("bag hint: `bag outline big.py`")
    link = work / "hint"
    os.symlink(SCRIPT, link)
    res = subprocess.run([str(link), "cat big.py"], cwd=work, capture_output=True, text=True, timeout=30)
    assert "bag outline" in res.stdout


def test_shell_filter_lets_every_hint_through(work: Path) -> None:
    """The word list in the script must cover the rules in Python."""
    params = next(m for m in test_advises.pytestmark if m.name == "parametrize").args[1]
    for command, says in params:
        assert says in _hook("", command, cwd=work).stdout, command


def test_hooks_agent_prints_the_setup_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert cli.main(["hooks", "agent"]) == 0
    out = capsys.readouterr().out
    snippet = json.loads("".join(ln for ln in out.splitlines(True) if not ln.startswith("#")))
    entry, = snippet["hooks"]["PreToolUse"]
    assert entry["matcher"] == "Bash" and entry["hooks"][0]["command"] == hook_command()
    assert not list(tmp_path.iterdir())
