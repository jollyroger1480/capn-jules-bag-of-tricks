"""Recent-changes snapshot (`bag recent`).

Answers "what changed lately, so where do I resume": uncommitted paths, the
last few commits with their touched files, and (outside git or with --mtime)
recently modified files. Every list is capped with an explicit "+N more".
Paths are relative to the directory asked about; in a subdirectory of a repo
only changes under it are listed.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .repo_map import IGNORE_DIRS
from .safety import git_cmd, is_secret_name, redact, strip_control

GIT_TIMEOUT = 10
FILES_PER_COMMIT = 6
SUBJECT_CHARS = 90


def _git(root: Path, *args: str) -> bytes | None:
    """Stdout of a read-only git command, or None when it failed."""
    try:
        proc = subprocess.run(
            git_cmd(root, "--no-optional-locks", *args), capture_output=True, timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _show(raw: str) -> str:
    """A path safe to print: one line, no escapes, no undecodable bytes."""
    return strip_control(os.fsencode(raw).decode("utf-8", errors="replace")).replace("\n", " ")


def _hidden(raw: str) -> bool:
    return is_secret_name(os.path.basename(raw.rstrip("/")))


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"


def _uncommitted(root: Path, prefix: str) -> list[dict[str, str]] | None:
    """Changed paths, or None when git could not tell."""
    out = _git(root, "status", "--porcelain=v1", "-z", "--", ".")
    if out is None:
        return None
    tokens = iter(out.split(b"\x00"))
    entries: list[dict[str, str]] = []
    for token in tokens:
        entry = os.fsdecode(token)
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            next(tokens, None)  # the old name
        entries.append({"status": code.strip(), "path": path.removeprefix(prefix) or "."})
    entries.sort(key=lambda item: item["path"])
    return entries


def _recent_commits(root: Path, prefix: str, count: int) -> list[dict[str, Any]]:
    if count <= 0:
        return []
    mark = f"\x1e{secrets.token_hex(8)}\x1f"  # cannot occur in a subject or a file name
    # One call for all commits. --no-show-signature: that setting would run the repo's gpg.program.
    base = ["log", f"-n{count}", "--no-color", "--no-show-signature", "--no-ext-diff", "--no-textconv",
            f"--format={mark}%h%x1f%ct%x1f%s", "--name-only", "-z"]
    out = _git(root, *base, "--diff-merges=first-parent", "--", ".")
    if out is None:  # git before 2.31: merges list no files
        out = _git(root, *base, "--", ".")
    if not out:
        return []
    now = time.time()
    commits: list[dict[str, Any]] = []
    for chunk in out.split(mark.encode())[1:]:
        head, _, names = chunk.partition(b"\x00")
        sha, stamped, subject = (*head.split(b"\x1f", 2), b"", b"")[:3]
        try:
            when = float(stamped)
        except ValueError:
            when = now
        files = [os.fsdecode(n).removeprefix(prefix) for n in names.lstrip(b"\n").split(b"\x00") if n]
        shown = [_show(f) for f in files if not _hidden(f)][:FILES_PER_COMMIT]
        title = strip_control(redact(subject.decode("utf-8", errors="replace")))
        commits.append({
            "sha": sha.decode("ascii", errors="replace"),
            "age": _age(now - when),
            "age_seconds": int(max(0, now - when)),
            "subject": title if len(title) <= SUBJECT_CHARS else title[: SUBJECT_CHARS - 1] + "…",
            "files": shown,
            "files_total": len(files),
        })
    return commits


def _walk_recent(root: Path, days: float) -> list[dict[str, Any]]:
    now = time.time()
    cutoff = now - max(0, days) * 86400
    out: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS and not d.startswith(".")]
        for name in filenames:
            if is_secret_name(name):
                continue
            full = os.path.join(dirpath, name)
            try:
                info = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_mtime < cutoff:
                continue
            out.append({
                "path": os.path.relpath(full, root),
                "mtime": int(info.st_mtime),
                "age_seconds": int(max(0, now - info.st_mtime)),
                "age": _age(now - info.st_mtime),
            })
    out.sort(key=lambda item: (-item["mtime"], item["path"]))
    return out


def _collect(root: Path, *, limit: int, commits: int, days: float, include_mtime: bool) -> dict[str, Any]:
    asked = root
    root = Path(root).resolve()
    if not root.is_dir():
        kind = "not a directory" if root.exists() else "no such directory"
        raise NotADirectoryError(f"{kind}: {strip_control(str(asked))}")
    limit = max(0, limit)
    top_raw = _git(root, "rev-parse", "--show-toplevel")
    is_git = bool(top_raw and top_raw.strip())
    top = Path(os.fsdecode(top_raw).removesuffix("\n")) if is_git else root
    try:
        sub = root.relative_to(top).as_posix()
    except ValueError:
        sub = "."
    prefix = "" if sub == "." else sub + "/"

    changed = _uncommitted(root, prefix) if is_git else []
    commit_list = _recent_commits(root, prefix, commits) if is_git else []
    want_mtime = include_mtime or not is_git
    modified = _walk_recent(root, days) if want_mtime else []

    title = _show(f"{top.name or top}/{prefix}".rstrip("/"))
    lines: list[str] = [f"# recent: {title}" + (" (git)" if is_git else "")]
    shown_changed = [{**e, "path": _show(e["path"])} for e in changed or [] if not _hidden(e["path"])][:limit]
    shown_modified = [{**m, "path": _show(m["path"])} for m in modified[:limit]]

    if is_git:
        if changed is None:
            lines.append("uncommitted: unknown (git status failed)")
        elif not changed:
            lines.append("uncommitted: clean")
        else:
            lines.append(f"uncommitted ({len(changed)}):")
            lines.extend(f" {item['status']:<2} {item['path']}" for item in shown_changed)
            secret = sum(1 for e in changed if _hidden(e["path"]))
            hidden = len(changed) - len(shown_changed) - secret
            if hidden > 0:
                lines.append(f" +{hidden} more")
            if secret:
                lines.append(f" +{secret} secret-named, not shown")
        if commit_list:
            lines.append(f"commits (last {len(commit_list)}):")
            for commit in commit_list:
                lines.append(f"{commit['sha']} {commit['age']} {commit['subject']}")
                lines.extend(f"  {name}" for name in commit["files"])
                extra = commit["files_total"] - len(commit["files"])
                if extra > 0:
                    lines.append(f"  +{extra} more")
        elif commits > 0:
            lines.append("commits: none")

    if want_mtime:
        lines.append(f"modified in last {days}d ({len(modified)}):")
        lines.extend(f"  {item['age']}  {item['path']}" for item in shown_modified)
        if len(modified) > len(shown_modified):
            lines.append(f"  +{len(modified) - len(shown_modified)} more")

    return {
        "root": str(root),
        "is_git": is_git,
        "uncommitted": shown_changed,
        "uncommitted_total": None if changed is None else len(changed),
        "commits": commit_list,
        "modified": shown_modified,
        "modified_total": len(modified),
        "days": days,
        "text": "\n".join(lines) + "\n",
    }


def recent_files(
    root: Path = Path("."),
    *,
    limit: int = 20,
    commits: int = 5,
    days: int = 3,
) -> dict[str, Any]:
    """Summarise uncommitted work, recent commits, and (outside git) fresh files."""
    return _collect(Path(root), limit=limit, commits=commits, days=days, include_mtime=False)


def cli_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("path", nargs="?", type=Path, default=Path("."), help="Directory or repo (default: .)")
    p.add_argument("-n", "--limit", type=int, default=20, help="Max items per list (default: 20)")
    p.add_argument("--commits", type=int, default=5, help="Recent commits to show (default: 5)")
    p.add_argument("--days", type=int, default=3, help="Modified-within window in days (default: 3)")
    p.add_argument("--mtime", action="store_true", help="Also list files modified within --days")
    p.add_argument("--json", action="store_true")


def cli_run(args: argparse.Namespace) -> int:
    try:
        result = _collect(
            Path(args.path),
            limit=args.limit,
            commits=args.commits,
            days=args.days,
            include_mtime=args.mtime,
        )
    except (OSError, ValueError) as exc:
        print(f"bag recent: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({k: v for k, v in result.items() if k != "text"}, indent=2))
    else:
        sys.stdout.write(result["text"])
    return 0
