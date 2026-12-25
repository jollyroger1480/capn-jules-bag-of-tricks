"""`bag do`: exact run, search, quoting, the danger refusal, and the private file."""
from __future__ import annotations

import io
import json
import stat
from pathlib import Path

import pytest

from bag_of_tricks import cheat_sheet, config
from bag_of_tricks.cli import main as cli_main


@pytest.fixture(autouse=True)
def _private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # no terminal
    return tmp_path / "cfg" / "commands.json"


def _add(name: str, cmd: str, *extra: str) -> int:
    return cli_main(["do", "--add", name, cmd, "--what", "Test entry.", *extra])


def test_exact_run_shows_command_and_passes_exit_code(capfd: pytest.CaptureFixture[str]) -> None:
    assert _add("say", "printf '%s|' {a} {b=two}; exit {code=0}") == 0
    capfd.readouterr()
    assert cli_main(["do", "say", "one"]) == 0
    cap = capfd.readouterr()
    assert cap.out == "one|two|" and cap.err.startswith("$ printf")
    assert cli_main(["do", "say", "code=7", "x=y", "z"]) == 7
    assert capfd.readouterr().out == "x=y|z|"


def test_missing_and_extra_arguments_run_nothing(capfd: pytest.CaptureFixture[str]) -> None:
    _add("say", "echo ran {a}")
    capfd.readouterr()
    assert cli_main(["do", "say"]) == 2
    assert cli_main(["do", "say", "1", "2"]) == 2
    assert "ran" not in capfd.readouterr().out


@pytest.mark.parametrize("hostile", [
    "a b", "x; touch PWNED", "$(touch PWNED)", "`touch PWNED`", "'; touch PWNED; '", "a\ntouch PWNED", "*",
])
def test_hostile_argument_stays_one_word(hostile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                         capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    _add("show", "printf '[%s]' {f}")
    capfd.readouterr()
    assert cli_main(["do", "show", hostile]) == 0
    assert capfd.readouterr().out == f"[{hostile}]"
    assert not (tmp_path / "PWNED").exists()


def test_home_folder_still_expands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                   capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _add("show", "printf %s {f=~/a b}")
    capfd.readouterr()
    assert cli_main(["do", "show"]) == 0
    assert capfd.readouterr().out == f"{tmp_path}/a b"


@pytest.mark.parametrize("cmd", [
    'grep "{p}" .', "echo '{p}'", 'echo "$(du {p})"', "ssh nas du {p}", "eval echo {p}", "true # {p}",
    "cat <<E\n{p}\nE",
])
def test_unsafe_placeholder_positions_are_refused(cmd: str, _private: Path) -> None:
    assert _add("bad", cmd) == 2
    assert not _private.exists()


def test_shell_braces_are_left_alone(capfd: pytest.CaptureFixture[str]) -> None:
    _add("awk", "v=ok; echo ${v} | awk '{print $1}'")
    capfd.readouterr()
    assert cli_main(["do", "awk"]) == 0
    assert capfd.readouterr().out == "ok\n"


def test_box_runs_over_ssh_and_rejects_option_like_host() -> None:
    entry = {"name": "up", "cmd": "du {p}", "args": {"p": "a b", "h": "nas"}, "box": "{h}"}
    assert cheat_sheet.fill(entry, []) == ["ssh", "nas", "du 'a b'"]
    with pytest.raises(cheat_sheet.SheetError):
        cheat_sheet.fill(entry, ["h=-oProxyCommand=x"])


def test_no_match_and_partial_match_run_nothing(capfd: pytest.CaptureFixture[str]) -> None:
    _add("say-hello", "echo RAN")
    capfd.readouterr()
    assert cli_main(["do", "zzzz"]) == 1
    assert "no entry matches" in capfd.readouterr().err
    assert cli_main(["do", "hello"]) == 1
    cap = capfd.readouterr()
    assert "say-hello" in cap.out and "RAN" not in cap.out


def test_danger_is_refused_without_a_terminal(capfd: pytest.CaptureFixture[str]) -> None:
    _add("boom", "echo RAN", "--danger")
    capfd.readouterr()
    assert cli_main(["do", "boom"]) == 2
    cap = capfd.readouterr()
    assert "RAN" not in cap.out and "--yes" in cap.err
    assert cli_main(["do", "boom", "--yes"]) == 0
    assert capfd.readouterr().out == "RAN\n"


@pytest.mark.parametrize(("answer", "code"), [("n\n", 1), ("\n", 1), ("y\n", 0)])
def test_danger_asks_on_a_terminal(answer: str, code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    _add("boom", "true", "--danger")
    tty = io.StringIO(answer)
    tty.isatty = lambda: True  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stdin", tty)
    assert cli_main(["do", "boom"]) == code


@pytest.mark.parametrize("text", ["{not json", "[]", '{"commands": [{"name": "x"}]}'])
def test_broken_file_is_reported_and_never_overwritten(text: str, _private: Path,
                                                       capfd: pytest.CaptureFixture[str]) -> None:
    _private.parent.mkdir()
    _private.write_text(text)
    for argv in (["do", "--list"], ["do", "--add", "a", "true", "--what", "w"], ["do", "--remove", "a"]):
        assert cli_main(argv) == 2
        assert str(_private) in capfd.readouterr().err
    assert _private.read_text() == text


def test_missing_file_shows_the_examples(_private: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["do"]) == 0
    assert "disk-free" in capfd.readouterr().out
    assert cli_main(["do", "--remove", "disk-free"]) == 2
    assert not _private.exists()
    for e in cheat_sheet.EXAMPLES:
        cheat_sheet.check_template(e["cmd"], set(e.get("args", {})))


def test_add_show_list_remove(_private: Path, capfd: pytest.CaptureFixture[str]) -> None:
    assert _add("say", "echo {w=hi}", "--tag", "talk") == 0
    assert stat.S_IMODE(_private.stat().st_mode) == 0o600
    capfd.readouterr()
    assert cli_main(["do", "--show", "say", "--json"]) == 0
    assert json.loads(capfd.readouterr().out)["args"] == {"w": "hi"}
    assert cli_main(["do", "--list", "talk"]) == 0
    out = capfd.readouterr().out
    assert "say" in out and "disk-free" not in out
    assert cli_main(["do", "--remove", "say"]) == 0
    assert json.loads(_private.read_text()) == {"commands": []}


def test_add_refuses_a_key(_private: Path) -> None:
    assert _add("leak", "curl -H 'Authorization: Bearer sk-" + "a1B2c3D4" * 6 + "' x") == 2
    assert not _private.exists()
