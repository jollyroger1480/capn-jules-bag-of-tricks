"""Tests for `bag tree`: recursive totals, depth, caps, ignores and CLI hooks."""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest

from bag_of_tricks import tree_view as tv
from bag_of_tricks.tree_view import tree_view


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser()
    tv.cli_args(p)
    return p


def test_basic_totals_largest_first_and_per_dir_cap(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    src = root / "src"
    src.mkdir(parents=True)
    (src / "small.py").write_text("x", encoding="utf-8")
    (src / "big.py").write_text("y" * 5000, encoding="utf-8")
    (src / "mid.py").write_text("z" * 300, encoding="utf-8")
    for i in range(9):
        (src / f"gen{i}.txt").write_text("g" * (10 + i), encoding="utf-8")
    (root / "README.md").write_text("r", encoding="utf-8")

    res = tree_view(root, depth=1, max_entries=60)
    text = res["text"]
    assert text.startswith("proj/  13 files,")
    assert "src/  12 files," in text and "src/" in text
    assert res["dirs"] == 1 and res["files"] == 13
    assert "+4 more files" in text
    # Files inside src are largest first: big.py appears before mid.py.
    assert text.index("big.py") < text.index("mid.py")
    assert res["text"].endswith("\n")


def test_depth_summarises_deeper_dirs(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    deep = root / "src" / "deep" / "inner"
    deep.mkdir(parents=True)
    (deep / "leaf.py").write_text("x", encoding="utf-8")

    text = tree_view(root, depth=1)["text"]
    assert "src/  1 files," in text
    assert "deep/" in text and "inner/" not in text
    assert "leaf.py" not in text


def test_dirs_only_and_max_entries_cap(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "one.txt").write_text("1", encoding="utf-8")
    for i in range(10):
        d = root / f"d{i}"
        d.mkdir()
        (d / "f.txt").write_text("x", encoding="utf-8")

    only = tree_view(root, depth=1, show_files=False, max_entries=100)
    assert "one.txt" not in only["text"] and "f.txt" not in only["text"]

    capped = tree_view(root, depth=1, max_entries=5)
    lines = capped["text"].rstrip("\n").split("\n")
    assert len(lines) == 5
    assert lines[-1].startswith("+") and lines[-1].endswith("more entries")
    assert capped["truncated"] is True


def test_skips_secrets_dot_dirs_and_ignored_dirs(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "keep.py").write_text("x", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    hidden = root / ".hidden"
    hidden.mkdir()
    (hidden / "inside.py").write_text("x", encoding="utf-8")
    modules = root / "node_modules"
    modules.mkdir()
    (modules / "lib.js").write_text("x", encoding="utf-8")

    text = tree_view(root, depth=2)["text"]
    assert "keep.py" in text
    assert ".env" not in text and "inside.py" not in text and "lib.js" not in text


def test_git_repo_respects_gitignore(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (repo / "tracked.py").write_text("x", encoding="utf-8")
    (repo / "untracked.py").write_text("y", encoding="utf-8")
    ignored = repo / "ignored"
    ignored.mkdir()
    (ignored / "skip.py").write_text("z", encoding="utf-8")

    res = tree_view(repo)
    assert res["engine"] == "git"
    assert "tracked.py" in res["text"] and "untracked.py" in res["text"]
    assert "skip.py" not in res["text"]


def test_cli_json_and_errors(tmp_path: Path, capsys) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")

    assert tv.cli_run(_parser().parse_args(["--json", "--dirs-only", str(root)])) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"] == 1 and "text" not in payload

    assert tv.cli_run(_parser().parse_args([str(tmp_path / "missing")])) == 2
    assert "bag tree:" in capsys.readouterr().err

    with pytest.raises(NotADirectoryError):
        tree_view(root / "a.txt")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    return repo


def test_cap_keeps_every_top_level_dir(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    for d in ("aaa", "zzz"):
        for i in range(12):
            sub = root / d / f"s{i:02}"
            sub.mkdir(parents=True)
            (sub / "f.txt").write_text("x", encoding="utf-8")
    res = tree_view(root, depth=2, max_entries=10)
    lines = res["text"].splitlines()
    assert any(ln.startswith("  zzz/") for ln in lines)
    full = tree_view(root, depth=2, max_entries=0)
    assert lines[-1] == f"+{len(full['text'].splitlines()) - 9} more entries"


def test_skipped_dirs_are_named(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for d in (".github", "build", "src"):
        (repo / d).mkdir()
        (repo / d / "f").write_text("x", encoding="utf-8")
    assert "(skipped: .github, build)" in tree_view(repo)["text"].splitlines()[0]


def test_nested_repo_symlink_secret_and_escape_names(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    inner = repo / "inner"
    inner.mkdir()
    subprocess.run(["git", "init", "-q", str(inner)], check=True, capture_output=True)
    (inner / "x.py").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("x" * 99, encoding="utf-8")
    (repo / "link.txt").symlink_to(outside)
    (repo / "ID_RSA.bak").write_text("x", encoding="utf-8")
    (repo / "a\x1b[31mb").write_text("x", encoding="utf-8")
    res = tree_view(repo)
    assert "inner/  separate git repo" in res["text"]
    assert res["files"] == 1
    assert "link.txt" not in res["text"] and "ID_RSA" not in res["text"] and "\x1b" not in res["text"]


def test_ignored_directory_is_walked(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / ".gitignore").write_text("data/\n", encoding="utf-8")
    (repo / "data").mkdir()
    (repo / "data" / "row.csv").write_text("x", encoding="utf-8")
    res = tree_view(repo / "data")
    assert res["engine"] == "walk" and "row.csv" in res["text"]


def test_unmerged_file_counted_once(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "a").write_text("x", encoding="utf-8")
    blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "a"], check=True, capture_output=True, text=True).stdout.strip()
    stages = "".join(f"100644 {blob} {n}\ta\n" for n in (1, 2, 3))
    subprocess.run(["git", "-C", str(repo), "update-index", "--index-info"], input=stages, text=True, check=True)
    assert tree_view(repo)["files"] == 1


def test_very_deep_tree_does_not_crash(tmp_path: Path) -> None:
    rel = [("d/" * 3000) + "f"]
    tree, dirs = tv._build_tree(tmp_path, [], set())
    assert dirs == 0 and tree["count"] == 0
    tv._build_tree(tmp_path, rel, set())
    deep = tmp_path / "/".join("d" * 400)
    deep.mkdir(parents=True)
    (deep / "f").write_text("x", encoding="utf-8")
    assert tree_view(tmp_path, depth=10_000)["files"] == 1
