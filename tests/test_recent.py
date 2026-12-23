"""Tests for `bag recent`: uncommitted work, commits, mtime mode and CLI hooks."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from bag_of_tricks import recent as rc
from bag_of_tricks.recent import recent_files


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    rc.cli_args(p)
    return p


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    return repo


def test_git_uncommitted_and_commits(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("print(1)\n", encoding="utf-8")
    (repo / "b.py").write_text("print(2)\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial work")
    (repo / "a.py").write_text("print(1)\nprint(3)\n", encoding="utf-8")
    (repo / "new.txt").write_text("x", encoding="utf-8")

    res = recent_files(repo)
    assert res["is_git"] is True
    statuses = {item["path"]: item["status"] for item in res["uncommitted"]}
    assert statuses["a.py"] == "M"
    assert statuses["new.txt"] == "??"
    commit = res["commits"][0]
    assert commit["subject"] == "initial work"
    assert len(commit["sha"]) >= 7 and commit["age"].endswith("ago")
    assert set(commit["files"]) == {"a.py", "b.py"}
    assert "uncommitted (2)" in res["text"]
    assert "initial work" in res["text"]
    assert "modified in last" not in res["text"]


def test_limit_and_per_commit_file_cap(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    for i in range(8):
        (repo / f"f{i}.py").write_text(str(i), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "eight files")
    for i in range(5):
        (repo / f"new{i}.txt").write_text("x", encoding="utf-8")

    res = recent_files(repo, limit=2)
    assert len(res["uncommitted"]) == 2
    assert res["uncommitted_total"] == 5
    assert " +3 more" in res["text"]
    commit = res["commits"][0]
    assert len(commit["files"]) == 6 and commit["files_total"] == 8
    assert "  +2 more" in res["text"]


def test_mtime_only_mode_skips_old_secrets_and_noise(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    fresh = root / "fresh.txt"
    fresh.write_text("hi", encoding="utf-8")
    old = root / "old.txt"
    old.write_text("old", encoding="utf-8")
    os.utime(old, (time.time() - 10 * 86400, time.time() - 10 * 86400))
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    noise = root / "node_modules"
    noise.mkdir()
    (noise / "lib.js").write_text("x", encoding="utf-8")

    res = recent_files(root, limit=1, days=3)
    assert res["is_git"] is False
    assert [item["path"] for item in res["modified"]] == ["fresh.txt"]
    assert res["modified_total"] == 1
    assert "modified in last 3d (1)" in res["text"]
    assert "old.txt" not in res["text"] and "SECRET" not in res["text"]


def test_cli_mtime_json_and_error(tmp_path: Path, capsys) -> None:
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("x", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    args = _parser().parse_args(["--mtime", "--json", str(repo)])
    assert rc.cli_run(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "text" not in payload
    assert payload["modified_total"] >= 1

    assert rc.cli_run(_parser().parse_args([str(tmp_path / "missing")])) == 2
    assert "bag recent:" in capsys.readouterr().err


FAKE = "ghp_" + "a1B2" * 9


def test_odd_names_bad_bytes_and_secret_subject(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "caf\u00e9 x.py").write_text("1", encoding="utf-8")
    (repo / "esc\x1b[31m.py").write_text("1", encoding="utf-8")
    _git(repo, "add", "-A")
    msg = tmp_path / "msg"
    msg.write_bytes(b"caf\xe9 " + FAKE.encode() + b"\n")
    _git(repo, "-c", "i18n.commitEncoding=utf-8", "commit", "-qF", str(msg))
    text = recent_files(repo)["text"]
    assert "caf\u00e9 x.py" in text  # not "caf\\303\\251"
    assert "\x1b" not in text and FAKE not in text


def test_merge_commit_lists_its_files(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "a").write_text("1", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    main = _git(repo, "branch", "--show-current").stdout.strip()
    _git(repo, "checkout", "-qb", "side")
    (repo / "b").write_text("1", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "side work")
    _git(repo, "checkout", "-q", main)
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    merge = next(c for c in recent_files(repo)["commits"] if c["subject"] == "merge side")
    assert merge["files"] == ["b"]


def test_subdirectory_is_scoped_and_relative(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    for d in ("one", "two"):
        (repo / d).mkdir()
        (repo / d / "f.py").write_text("1", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", f"add {d}")
    for d in ("one", "two"):
        (repo / d / "f.py").write_text("changed", encoding="utf-8")
    res = recent_files(repo / "one")
    assert [e["path"] for e in res["uncommitted"]] == ["f.py"]
    assert [(c["subject"], c["files"]) for c in res["commits"]] == [("add one", ["f.py"])]
    assert res["text"].startswith("# recent: repo/one (git)")


def test_failed_status_is_not_reported_clean(tmp_path: Path, monkeypatch) -> None:
    repo = _init_repo(tmp_path)
    real = rc._git
    monkeypatch.setattr(rc, "_git", lambda root, *a: None if a[0] == "status" else real(root, *a))
    text = recent_files(repo)["text"]
    assert "unknown" in text and "clean" not in text


def test_repo_config_cannot_run_a_program(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    (repo / "a").write_text("1", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    # Give the commit a signature so git would call gpg.program on it.
    raw = _git(repo, "cat-file", "commit", "HEAD").stdout
    head, body = raw.split("\n\n", 1)
    signed = f"{head}\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n abcd\n -----END PGP SIGNATURE-----\n\n{body}"
    sha = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=signed, capture_output=True, text=True, check=True,
    ).stdout.strip()
    _git(repo, "reset", "-q", "--soft", sha)
    marker = tmp_path / "ran"
    evil = tmp_path / "evil.sh"
    evil.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    evil.chmod(0o755)
    _git(repo, "config", "log.showSignature", "true")
    _git(repo, "config", "gpg.program", str(evil))
    _git(repo, "config", "core.fsmonitor", str(evil))
    assert recent_files(repo)["commits"][0]["subject"] == "base"
    assert not marker.exists()


def test_secret_names_counted_not_printed_and_file_path_rejected(tmp_path: Path, capsys) -> None:
    repo = _init_repo(tmp_path)
    (repo / "id_rsa.bak").write_text("x", encoding="utf-8")
    (repo / "ok.py").write_text("x", encoding="utf-8")
    text = recent_files(repo)["text"]
    assert "id_rsa" not in text and "uncommitted (2)" in text and "+1 secret-named" in text
    assert rc.cli_run(_parser().parse_args([str(repo / "ok.py")])) == 2
    assert "not a directory" in capsys.readouterr().err
