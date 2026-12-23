"""Hardening of the reading commands: grep, ctx, diff, log, json."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from bag_of_tricks import ctx_pack, diff_smart, grep_compact, safety
from bag_of_tricks.diff_smart import smart_diff, summarize_raw_diff
from bag_of_tricks.grep_compact import compact_grep
from bag_of_tricks.json_peek import peek_json
from bag_of_tricks.log_compact import ANSI_RE, ERROR_LINE_RE, compact_log

FAKE_KEY = "sk-" + "a" * 40


def _git(repo: Path, *args: str, check: bool = True) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
                   check=check, capture_output=True)


def _repo(tmp_path: Path, files: dict[str, str | bytes]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _write(repo, files)
    _git(repo, "add", "-Af")
    _git(repo, "commit", "-m", "init")
    return repo


def _write(repo: Path, files: dict[str, str | bytes]) -> None:
    for name, data in files.items():
        fp = repo / name
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(data.encode() if isinstance(data, str) else data)


# --- grep ----------------------------------------------------------------------

def test_grep_keeps_shared_secret_names() -> None:
    assert grep_compact.SECRET_GLOBS is safety.SECRET_GLOBS
    assert grep_compact._is_secret_name(".env.bak")


@pytest.mark.parametrize("engine", ["auto", "python"])
def test_grep_refuses_named_secret_file(tmp_path: Path, engine: str) -> None:
    (tmp_path / ".env").write_text("KEY=1\n")
    (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
    for name in (".env", "notes.txt"):
        with pytest.raises(ValueError, match="secret file"):
            compact_grep("KEY", tmp_path / name, engine=engine)
    assert compact_grep("KEY", tmp_path, engine=engine)["total_hits"] == 0


@pytest.mark.parametrize("engine", ["auto", "python"])
def test_grep_skips_secret_backups_and_redacts(tmp_path: Path, engine: str) -> None:
    (tmp_path / "prod.PEM.bak").write_text("needle\n")
    (tmp_path / "a\x1b[31m.txt").write_text("needle " + "x " * 45 + FAKE_KEY + "\n")
    res = compact_grep("needle", tmp_path, engine=engine)
    assert res["total_files"] == 1
    assert "\x1b" not in res["text"]
    assert "sk-aaaa" not in res["text"]


# --- ctx -----------------------------------------------------------------------

def test_ctx_git_calls_use_safe_prefix(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    hook = tmp_path / "fsmon.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    repo = _repo(tmp_path, {"a.txt": "x\n"})
    _git(repo, "config", "core.fsmonitor", str(hook))
    assert ctx_pack._git_info(repo)["is_git"] is True
    assert not marker.exists()


def test_ctx_readme_is_linear_clean_and_inside_repo(tmp_path: Path) -> None:
    d = tmp_path / "d"
    d.mkdir()
    (d / "README.md").write_text("# Ti\x1b[31mtle\n\n" + "<" * 900_000 + "\n")
    start = time.monotonic()
    text = ctx_pack._extract_readme_excerpt(d)
    assert time.monotonic() - start < 2
    assert "\x1b" not in text and text.startswith("Ti")

    outside = tmp_path / "outside.md"
    outside.write_text("private words\n")
    (d / "README.md").unlink()
    (d / "README.md").symlink_to(outside)
    assert ctx_pack._extract_readme_excerpt(d) == ""


def test_ctx_strips_control_from_changed_paths(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.txt": "x\n"})
    (repo / "ev\x1b[2Jil\nname").write_text("x")
    assert ctx_pack._git_info(repo)["changed_paths"] == ["?? ev[2Jil name"]


def test_ctx_reports_missing_git_and_status_timeout(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path, {"a.txt": "x\n"})
    orig = ctx_pack._run_git

    def slow_status(r, args, **kw):
        if args[0] == "status":
            raise subprocess.TimeoutExpired(args, 8)
        return orig(r, args, **kw)

    monkeypatch.setattr(ctx_pack, "_run_git", slow_status)
    res = ctx_pack.build_context_pack(repo, cache_dir=tmp_path / "cache")
    assert "status timed out" in res["text"] and "dirty=" not in res["text"]
    assert res["dirty_count"] is None

    monkeypatch.setattr(ctx_pack, "_run_git", orig)
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    res = ctx_pack.build_context_pack(repo, cache_dir=tmp_path / "cache")
    assert "git unavailable" in res["text"]


# --- diff ----------------------------------------------------------------------

def test_diff_ignores_prefix_config_and_textconv(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    repo = _repo(tmp_path, {"café.txt": b"caf\xe9 one\n", ".gitattributes": "*.txt diff=evil\n"})
    _git(repo, "config", "diff.noprefix", "true")
    _git(repo, "config", "diff.evil.textconv", f"touch {marker}; cat")
    _write(repo, {"café.txt": b"caf\xe9 two\n"})
    res = smart_diff(repo)
    assert res["summary_lines"] == ["café.txt (+1/-1)"]
    assert "+caf\ufffd two" in res["text"]
    assert not marker.exists()


def test_diff_base_cannot_be_an_option(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.txt": "x\n"})
    out = tmp_path / "written"
    assert "cannot start with '-'" in smart_diff(repo, base=f"--output={out}")["error"]
    assert not out.exists()
    _write(repo, {"a.txt": "y\n"})
    assert smart_diff(repo, base="HEAD")["files_changed"] == 1


def test_diff_splits_merge_conflict_files(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"a.py": "def f():\n    return 0\n", "b.txt": "0\n"})
    _git(repo, "checkout", "-b", "side")
    _write(repo, {"a.py": "def f():\n    return 1\n", "b.txt": "1\n"})
    _git(repo, "commit", "-am", "side")
    _git(repo, "checkout", "main")
    _write(repo, {"a.py": "def f():\n    return 2\n", "b.txt": "2\n"})
    _git(repo, "commit", "-am", "main")
    _git(repo, "merge", "side", check=False)
    _write(repo, {"a.py": "def f():\n    return 3\n"})
    res = smart_diff(repo)
    assert "diff --cc a.py" in res["text"]
    assert res["files_changed"] == 2
    assert {"file": "a.py", "symbol": "f", "added": 1, "removed": 2} in res["symbols"]


def test_diff_deleted_line_uses_new_file_position_from_subdir(tmp_path: Path) -> None:
    head = "".join(f"X{i} = {i}\n" for i in range(20))
    pad = "".join(f"    a{i} = {i}\n" for i in range(12))
    funcs = f"def alpha():\n{pad}\n\ndef beta():\n{pad}    gone = 1\n    return 2\n"
    repo = _repo(tmp_path, {"pkg/m.py": head + funcs, "sub/x.txt": "x\n"})
    _write(repo, {"pkg/m.py": funcs.replace("    gone = 1\n", "")})
    entries = {s["symbol"]: s["removed"] for s in smart_diff(repo / "sub")["symbols"]}
    assert entries["beta"] == 1


def test_diff_secret_body_omitted_and_text_redacted(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {".env": "A=1\n", "app.cfg": "x\n"})
    _write(repo, {".env": "A=hunter-two\n", "app.cfg": "SVC_TOKEN=" + "q1" * 10 + "\n" + FAKE_KEY + "\n"})
    text = smart_diff(repo)["text"]
    assert "diff --git a/.env b/.env" in text and "body omitted" in text
    assert "hunter-two" not in text
    assert "q1" * 10 not in text and FAKE_KEY not in text


def test_diff_file_content_cannot_rename_a_section(tmp_path: Path) -> None:
    raw = ("diff --git a/.env b/.env\n--- a/.env\n+++ b/.env\n@@ -1 +1,2 @@\n-A=1\n"
           "+B=topsecret\rdiff --git a/ok b/ok\n+++ b/ok.txt\n")
    res = summarize_raw_diff(raw, tmp_path)
    assert [s["file"] for s in res["symbols"]] == [".env"]
    assert "topsecret" not in res["text"]


def test_diff_unquotes_git_header_names(tmp_path: Path) -> None:
    assert diff_smart._header_path(r'"b/a\"\303\251\t.py"') == 'b/a"é\t.py'


# --- log -----------------------------------------------------------------------

def test_log_ansi_is_linear_and_covers_osc_st() -> None:
    assert ANSI_RE.sub("", "\x1b]8;;http://x\x1b\\link\x1b]8;;\x1b\\ \x1b]0;t\x07ok\x1b(B") == "link ok"
    start = time.monotonic()
    ANSI_RE.sub("", "\x1b]" * 200_000)
    ERROR_LINE_RE.search("a" * 500_000)
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("line", [
    "requests.ConnectionError: x", "java.lang.NullPointerException", "--- FAIL: TestX (0.0s)",
    "FAIL: test_x", "panic: runtime",
])
def test_log_error_shapes(line: str) -> None:
    assert compact_log(f"ok\n{line}\n")["error_hits"] == 1


def test_log_traceback_window_reaches_exception_line() -> None:
    frames = [f'  File "m{i}.py", line {i}, in f{i}' for i in range(40)]
    raw = "\n".join(["Traceback (most recent call last):", *frames, "KeyboardInterrupt", *["noise %d" % i for i in range(50)]])
    res = compact_log(raw, context=1)
    assert "KeyboardInterrupt" in res["text"] and "f39" in res["text"]
    assert "noise 5" not in res["text"]


def test_log_truncation_keeps_errors_and_max_lines_exact() -> None:
    raw = "\n".join(f"ERROR: bad {i}" if i % 50 == 25 else f"line {i}" for i in range(500))
    text = compact_log(raw, max_lines=12)["text"]
    assert all(f"bad {i}" in text for i in range(25, 500, 50))
    clean = "\n".join(f"line {i}" for i in range(500))
    for src in (raw, clean):
        for limit in (0, 1, 2, 3, 7, 30):
            res = compact_log(src, max_lines=limit)
            assert len(res["text"].splitlines()) == res["kept_lines"] <= limit
        assert compact_log(src, max_lines=0)["text"] == ""
        assert compact_log(src, max_lines=1)["kept_lines"] == 1
    assert compact_log(raw, max_lines=1)["text"] == "ERROR: bad 25\n"


def test_log_redacts_even_repeated_lines() -> None:
    secret = "z9" * 12
    text = compact_log(f"API_TOKEN={secret}\n" * 3 + f"error with {FAKE_KEY}\n")["text"]
    assert secret not in text and FAKE_KEY not in text
    assert "(x3)" in text


# --- json ----------------------------------------------------------------------

def test_json_redacts_values_and_named_columns() -> None:
    jwt = ".".join(["eyJ" + "a" * 60, "eyJ" + "b" * 60, "c" * 40])
    opaque = "k7" * 12
    res = peek_json(json.dumps([{"api_key": opaque, "note": FAKE_KEY, "t": jwt}]))
    for bad in (opaque, FAKE_KEY, "eyJ" + "a" * 20):
        assert bad not in json.dumps(res)


def test_json_accepts_bom() -> None:
    raw = b"\xef\xbb\xbf" + b'{"a": 1}'
    for src in (raw, raw.decode("utf-8")):
        assert peek_json(src)["schema"] == "object{a: int}"


def test_json_schema_samples_whole_list_and_says_so() -> None:
    rows = [{"a": 1} for _ in range(100)]
    rows[50]["mid"] = "x"
    rows[-1]["late"] = None
    res = peek_json(json.dumps(rows))
    assert "mid: str" in res["schema"] and "late: null" in res["schema"]
    assert "schema from 10 of 100 rows" in res["text"]
    assert "schema from" not in peek_json(json.dumps(rows[:10]))["text"]
