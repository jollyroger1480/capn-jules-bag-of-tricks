"""Compact directory tree (`bag tree`).

Shows per-directory recursive file counts and sizes, only the largest few
files inside each shown level, and summarises deeper directories on a single
line. Uses `git ls-files` inside a repo so .gitignore is respected, otherwise a
plain os.walk. Total lines are capped with an explicit "+N more entries"; the
cap drops the deepest lines first, so every top-level directory stays visible.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

from .repo_map import IGNORE_DIRS
from .safety import git_cmd, is_secret_name, strip_control

GIT_TIMEOUT = 20
MAX_FILES_PER_DIR = 8
MAX_DEPTH = 100
MAX_WALK_FILES = 200_000
MAX_SKIP_NAMES = 5


def _human(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{size} B"


def _show(name: str) -> str:
    return strip_control(os.fsencode(name).decode("utf-8", errors="replace")).replace("\n", " ")


def _skip_dir(name: str) -> bool:
    return name in IGNORE_DIRS or name.startswith(".")


def _git_paths(root: Path) -> list[str] | None:
    """Tracked and untracked paths, or None when git cannot answer for this directory."""
    try:
        listed = subprocess.run(
            git_cmd(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "."),
            capture_output=True,
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.returncode != 0:
        return None
    # Unmerged files are listed once per stage. Nothing at all: an ignored directory, so walk it.
    return list(dict.fromkeys(os.fsdecode(c) for c in listed.stdout.split(b"\x00") if c)) or None


def _walk_paths(root: Path) -> tuple[list[str], set[str], bool]:
    """(file paths, skipped directory names, did it stop early)."""
    out: list[str] = []
    skipped: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        skipped.update(d for d in dirnames if _skip_dir(d))
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
        out.extend(os.path.relpath(os.path.join(dirpath, name), root) for name in filenames)
        if len(out) > MAX_WALK_FILES:
            return out[:MAX_WALK_FILES], skipped, True
    return out, skipped, False


def _node() -> dict[str, Any]:
    return {"dirs": {}, "files": [], "size": 0, "count": 0, "nested": False}


def _build_tree(root: Path, rel_paths: list[str], skipped: set[str]) -> tuple[dict[str, Any], int]:
    """(tree with recursive totals, number of directories)."""
    tree = _node()
    dirs = 0
    real_dirs: dict[str, bool] = {"": True}  # directory -> reached without a symlink

    def is_real(parents: list[str]) -> bool:
        whole = "/".join(parents)
        if whole not in real_dirs:
            at, ok = "", True
            for part in parents:
                at = f"{at}/{part}" if at else part
                if at not in real_dirs:
                    real_dirs[at] = ok and not os.path.islink(os.path.join(root, at))
                ok = real_dirs[at]
        return real_dirs[whole]

    for rel in rel_paths:
        parts = rel.rstrip("/").split("/")
        bad = next((p for p in parts[:-1] if _skip_dir(p)), None)
        if bad:
            skipped.add(bad)
            continue
        if is_secret_name(parts[-1]) or not is_real(parts[:-1]):
            continue
        try:
            info = os.lstat(os.path.join(root, rel.rstrip("/")))
        except OSError:
            continue  # deleted but still in the index
        nested = stat.S_ISDIR(info.st_mode)  # a submodule or a repo inside this repo
        if nested and _skip_dir(parts[-1]):
            skipped.add(parts[-1])
            continue
        if not nested and not stat.S_ISREG(info.st_mode):
            continue
        chain = [tree]
        for part in parts if nested else parts[:-1]:
            if part not in chain[-1]["dirs"]:
                chain[-1]["dirs"][part] = _node()
                dirs += 1
            chain.append(chain[-1]["dirs"][part])
        if nested:
            chain[-1]["nested"] = True
            continue
        chain[-1]["files"].append((parts[-1], info.st_size))
        for node in chain:
            node["count"] += 1
            node["size"] += info.st_size
    return tree, dirs


def _render(tree: dict[str, Any], header: str, depth: int, show_files: bool) -> list[tuple[int, str]]:
    """(level, line) pairs in display order."""
    lines: list[tuple[int, str]] = [(0, header)]

    def visit(node: dict[str, Any], level: int) -> None:
        indent = "  " * level
        if show_files:
            files = sorted(node["files"], key=lambda item: (-item[1], item[0]))[:MAX_FILES_PER_DIR]
            lines.extend((level, f"{indent}{_show(fname)}  {_human(size)}") for fname, size in files)
            hidden = len(node["files"]) - len(files)
            if hidden > 0:
                lines.append((level, f"{indent}+{hidden} more files"))
        for name in sorted(node["dirs"]):
            child = node["dirs"][name]
            facts = "separate git repo" if child["nested"] else f"{child['count']} files, {_human(child['size'])}"
            lines.append((level, f"{indent}{_show(name)}/  {facts}"))
            if level <= depth:
                visit(child, level + 1)

    visit(tree, 1)
    return lines


def tree_view(
    root: Path = Path("."),
    *,
    depth: int = 2,
    max_entries: int = 60,
    show_files: bool = True,
) -> dict[str, Any]:
    """Render a capped, size-annotated directory tree for `root`."""
    asked = strip_control(str(root))
    root = Path(root).resolve()
    if not root.exists():
        raise FileNotFoundError(f"no such directory: {asked}")
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {asked}")

    skipped: set[str] = set()
    stopped = False
    rel_paths = _git_paths(root)
    engine = "git" if rel_paths is not None else "walk"
    if rel_paths is None:
        rel_paths, skipped, stopped = _walk_paths(root)
    tree, dirs = _build_tree(root, rel_paths, skipped)

    header = f"{_show(root.name or str(root))}/  {tree['count']} files, {_human(tree['size'])}"
    if stopped:
        header += f" (stopped at {MAX_WALK_FILES} files, totals are partial)"
    if skipped:
        names = sorted(skipped)
        more = f", +{len(names) - MAX_SKIP_NAMES} more" if len(names) > MAX_SKIP_NAMES else ""
        header += f"  (skipped: {', '.join(_show(n) for n in names[:MAX_SKIP_NAMES])}{more})"
    ranked = _render(tree, header, min(max(0, depth), MAX_DEPTH), show_files)

    lines = [text for _, text in ranked]
    truncated = 0 < max_entries < len(lines)
    if truncated:
        keep = max(1, max_entries - 1)
        order = sorted(range(len(ranked)), key=lambda i: (ranked[i][0], i))[:keep]
        lines = [ranked[i][1] for i in sorted(order)] + [f"+{len(ranked) - keep} more entries"]

    return {
        "root": str(root),
        "engine": engine,
        "dirs": dirs,
        "files": tree["count"],
        "total_bytes": tree["size"],
        "skipped_dirs": sorted(_show(n) for n in skipped),
        "lines": len(lines),
        "truncated": truncated,
        "partial": stopped,
        "entries": lines,
        "text": "\n".join(lines) + "\n",
    }


def cli_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("path", nargs="?", type=Path, default=Path("."), help="Directory (default: .)")
    p.add_argument("-d", "--depth", type=int, default=2, help="Directory levels expanded (default: 2)")
    p.add_argument("-n", "--max-entries", type=int, default=60, help="Max output lines (default: 60)")
    p.add_argument("--dirs-only", action="store_true", help="Hide file lines")
    p.add_argument("--json", action="store_true")


def cli_run(args: argparse.Namespace) -> int:
    try:
        result = tree_view(
            Path(args.path),
            depth=args.depth,
            max_entries=args.max_entries,
            show_files=not args.dirs_only,
        )
    except (OSError, ValueError) as exc:
        print(f"bag tree: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({k: v for k, v in result.items() if k != "text"}, indent=2))
    else:
        sys.stdout.write(result["text"])
    return 0
