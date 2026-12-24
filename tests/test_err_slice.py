"""Tests for `bag err`."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bag_of_tricks.cli import main as cli_main
from bag_of_tricks.err_slice import slice_errors


@pytest.fixture
def proj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "proj"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").touch()
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text(
        "import json\n\n\ndef outer(x):\n    return inner(x)\n\n\n" + "# pad\n" * 20 + "def inner(x):\n    y = x + 1\n    return y / 0\n"
    )
    for name in ("a.c", "a.go", "a.rs", "a.ts", "a.js"):
        (root / "src" / name).write_text("".join(f"line{i}\n" for i in range(1, 31)))
    monkeypatch.chdir(root)
    return root


def test_real_python_traceback(proj: Path) -> None:
    code = "import sys; sys.path.insert(0, 'src'); import app; app.outer(1)"
    run = subprocess.run([sys.executable, "-c", code], cwd=proj, capture_output=True, text=True, timeout=30)
    res = slice_errors(run.stderr)
    assert res["messages"] == ["ZeroDivisionError: division by zero"]
    first, second = res["frames"]
    assert (first["line"], first["in"]) == (30, ["inner"])  # the failing call comes first
    assert (second["line"], second["in"]) == (5, ["outer"])
    assert [ln for ln in first["code"] if ln.startswith(">")] == [">  30 |     return y / 0"]


@pytest.mark.parametrize("text, name", [
    ("src/a.c:12:5: error: expected ';' before '}' token\n", "src/a.c"),
    ("error[E0308]: mismatched types\n  --> src/a.rs:12:9\n   |\n", "src/a.rs"),
    ("src/a.ts(12,5): error TS2322: Type 'x' is not assignable.\n", "src/a.ts"),
    ("TypeError: x is not a function\n    at run ({root}/src/a.js:12:7)\n    at node:internal/main:1:1\n", "{root}/src/a.js"),
    ("TypeError: x\n    at file://{root}/src/a.js:12:7\n", "{root}/src/a.js"),
    ("panic: boom\n\ngoroutine 1 [running]:\nmain.main()\n\t{root}/src/a.go:12 +0x1d\n", "{root}/src/a.go"),
    ("E       assert 1 == 2\n\nsrc/a.c:12: AssertionError\n", "src/a.c"),
])
def test_other_languages(text: str, name: str, proj: Path) -> None:
    res = slice_errors(text.replace("{root}", str(proj)))
    frame, = res["frames"]
    assert (frame["file"], frame["line"]) == (name.replace("{root}", str(proj)), 12)
    assert ">  12 | line12" in frame["code"]
    assert res["messages"]


def test_error_line_beats_a_warning_and_near_places_share_a_view(proj: Path) -> None:
    res = slice_errors(
        "src/a.go:3: note\nsrc/a.c:20:1: error: one\nsrc/a.c:21:1: error: two\n", frames=1
    )
    assert [(f["file"], f["line"]) for f in res["frames"]] == [("src/a.c", 20)]
    assert res["skipped"] == [{"file": "src/a.go", "line": 3, "why": "more"}]


def test_only_project_files_are_opened(proj: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.py"
    outside.write_text("hidden_outside = 1\n")
    (proj / ".env").write_text("HIDDEN_ENV=1\n")
    os.symlink(outside, proj / "link.py")
    lib = proj / "node_modules" / "x"
    lib.mkdir(parents=True)
    (lib / "i.js").write_text("hidden_lib\n")
    os.mkfifo(proj / "pipe.py")
    names = [str(outside), "../outside.py", ".env", "link.py", "node_modules/x/i.js", "gone.py", "pipe.py"]
    res = slice_errors("".join(f'  File "{n}", line 1, in f\n' for n in names) + "ValueError: bad\n")
    assert not res["frames"] and "hidden" not in json.dumps(res).lower()
    assert {s["file"]: s["why"] for s in res["skipped"]} == {
        str(outside): "outside the project", "../outside.py": "outside the project", ".env": "secret file",
        "link.py": "outside the project", "node_modules/x/i.js": "library", "gone.py": "no such file", "pipe.py": "no such file",
    }


def test_secrets_and_escapes_are_masked(proj: Path) -> None:
    token = "sk-" + "a1b2" * 10
    (proj / "src" / "k.py").write_text(f"key = '{token}'\n")
    res = slice_errors(f'  File "src/k.py", line 1, in f\nValueError: \x1b[31mbad {token}\n')
    assert res["frames"] and token not in res["text"] and "\x1b" not in res["text"]


def test_line_past_the_end(proj: Path) -> None:
    res = slice_errors("src/a.c:900: error: gone\n")
    assert res["frames"][0]["stale"] and "no such line now" in res["text"]


def test_cli(proj: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    (proj / "err.txt").write_text("src/a.c:12:5: error: bad\n")
    assert cli_main(["err", "err.txt", "-c", "1"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "src/a.c:12:5: error: bad", "# src/a.c:12", "   11 | line11", ">  12 | line12", "   13 | line13",
    ]
    assert cli_main(["err", "err.txt", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["frames"][0]["line"] == 12
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"all good\n")))
    assert cli_main(["err"]) == 1
    assert "no error found" in capsys.readouterr().err
    assert cli_main(["err", "missing.txt"]) == 2
