"""Unified git-hooks installer (`bag hooks`) & health check (`bag doctor`).

`bag hooks install [repo]` wires up:
  - pre-commit : runs `bag scrub --staged .` to block accidental secret / private-term leaks
  - post-commit & post-merge : refreshes `bag map` in the background so codemaps never go stale

`bag doctor` runs a fast local + fleet health diagnostic:
  - Index freshness & corruption (locations.json, tools.json, SQLite FTS5 search.db tables + mtime)
  - Broken symlinks in configured tool directories
  - Local filesystem disk usage warnings (>85%)
  - Optional parallel SSH fleet reachability summary
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from .config import expand_path, get_cache_dir, load_config
from .fleet_map import index_path as locations_index_path
from .fleet_ops import probe_fleet
from .fts_store import fts5_available, inspect_fts_db
from .repo_map import install_git_hooks, resolve_git_hooks_dir
from .tool_index import tools_index_path

PRECOMMIT_MARKER = "# bag-of-tricks pre-commit scrub"


def _ensure_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _insert_precommit_snippet(existing: str, snippet: str) -> str:
    """Insert pre-commit check after shebang / leading `set -...` lines (before any exit/exec)."""
    if not existing.strip():
        return "#!/usr/bin/env bash\n" + snippet.lstrip("\n")
    lines = existing.splitlines(keepends=True)
    insert_at = 0
    shebang = ""
    if lines[0].startswith("#!"):
        insert_at = 1
    else:
        shebang = "#!/usr/bin/env bash\n"
    while insert_at < len(lines) and (
        lines[insert_at].lstrip().startswith("set -") or not lines[insert_at].strip()
    ):
        insert_at += 1
    prefix = shebang + "".join(lines[:insert_at])
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    suffix = "".join(lines[insert_at:])
    return prefix + snippet + ("\n" + suffix if suffix else "")


def install_all_hooks(repo_dir: Path, *, bag_cmd: str = "bag") -> list[str]:
    """Install idempotent pre-commit secret scrub + post-commit/post-merge map hooks."""
    repo = repo_dir.resolve()
    git_dir = resolve_git_hooks_dir(repo)
    if git_dir is None:
        return []

    installed: list[str] = []

    # 1. pre-commit secret gate (scans staged files only so gitignored .env never blocks commits)
    pre = git_dir / "pre-commit"
    snippet = (
        f"\n{PRECOMMIT_MARKER}\n"
        f"if command -v {bag_cmd} >/dev/null 2>&1; then\n"
        f"  {bag_cmd} scrub --staged . || {{ echo 'Blocked commit: bag scrub detected secrets/blocklist hits.'; exit 1; }}\n"
        f"fi\n"
    )
    if pre.exists():
        txt = pre.read_text(encoding="utf-8", errors="ignore")
        if PRECOMMIT_MARKER not in txt:
            pre.write_text(_insert_precommit_snippet(txt, snippet), encoding="utf-8")
            installed.append("pre-commit")
        _ensure_executable(pre)
    else:
        pre.write_text("#!/usr/bin/env bash\nset -e\n" + snippet, encoding="utf-8")
        _ensure_executable(pre)
        installed.append("pre-commit")

    # 2. post-commit & post-merge codemap auto-refresh
    installed.extend(Path(h).name for h in install_git_hooks(repo, bag_cmd=bag_cmd))
    return installed


def _inspect_index(path: Path, max_age_sec: int) -> dict[str, Any]:
    if not path.is_file():
        return {
            "exists": False,
            "corrupt": False,
            "path": str(path),
            "stale": True,
            "count": 0,
            "age_hours": None,
            "updated_at": None,
            "mtime": None,
        }
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            raise ValueError("Index JSON root must be an object")
        mtime = path.stat().st_mtime
        updated_at = float(doc.get("updated_at", mtime))
        age = max(0.0, time.time() - updated_at)
        return {
            "exists": True,
            "corrupt": False,
            "path": str(path),
            "count": int(doc.get("count", 0)),
            "age_hours": round(age / 3600.0, 2),
            "updated_at": updated_at,
            "mtime": mtime,
            "stale": age > max_age_sec,
        }
    except (OSError, ValueError, TypeError):
        return {
            "exists": True,
            "corrupt": True,
            "path": str(path),
            "stale": True,
            "count": 0,
            "age_hours": None,
            "updated_at": None,
            "mtime": None,
        }


def _find_broken_symlinks(cfg: dict[str, Any]) -> list[str]:
    broken: list[str] = []
    for src_item in cfg.get("tools", {}).get("sources") or []:
        p = expand_path(str(src_item.get("path", "")))
        if not p.is_dir():
            continue
        try:
            for entry in os.scandir(p):
                if entry.is_symlink() and not Path(entry.path).exists():
                    broken.append(entry.path)
        except OSError:
            pass
    return sorted(broken)[:30]


def _check_disks(warn_pct: float = 85.0) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    seen_dev: set[int] = set()
    for mount in ("/", "/data", str(Path.home())):
        mp = Path(mount)
        if not mp.exists():
            continue
        try:
            dev = mp.stat().st_dev
            if dev in seen_dev:
                continue
            seen_dev.add(dev)
            du = shutil.disk_usage(mp)
            pct = round((du.used / max(1, du.total)) * 100.0, 1)
            checks.append({
                "mount": mount,
                "used_pct": pct,
                "free_gb": round(du.free / (1024**3), 1),
                "warn": pct >= warn_pct,
            })
        except OSError:
            pass
    return checks


def run_doctor(
    cfg: dict[str, Any] | None = None,
    *,
    cache_dir: Path | None = None,
    check_fleet: bool = True,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    cdir = cache_dir or get_cache_dir()
    max_age = int(cfg.get("locations", {}).get("max_age_sec") or 86400)

    loc_info = _inspect_index(locations_index_path(cdir), max_age)
    tool_info = _inspect_index(tools_index_path(cdir), max_age)
    fts_ok = fts5_available()
    fts_meta = inspect_fts_db(cdir)
    fts_stale = False
    if fts_meta["exists"] and fts_meta["mtime"] is not None:
        for idx_info in (loc_info, tool_info):
            if idx_info["exists"] and not idx_info.get("corrupt") and idx_info.get("updated_at") is not None:
                if fts_meta["mtime"] < float(idx_info["updated_at"]) - 1.0:
                    fts_stale = True
    fts_info = {
        "supported": fts_ok,
        "exists": fts_meta["exists"],
        "size_kb": fts_meta["size_kb"],
        "tables": fts_meta["tables"],
        "has_loc_fts": "loc_fts" in fts_meta["tables"],
        "has_tool_fts": "tool_fts" in fts_meta["tables"],
        "corrupt": fts_meta["corrupt"],
        "stale": fts_stale,
    }
    broken_links = _find_broken_symlinks(cfg)
    disks = _check_disks()
    fleet = probe_fleet(cfg) if check_fleet else []

    warnings: list[str] = []
    if not loc_info["exists"]:
        warnings.append("Location index missing — run: bag refresh")
    elif loc_info.get("corrupt"):
        warnings.append("Location index is CORRUPT — run: bag refresh")
    elif loc_info.get("stale"):
        warnings.append(f"Location index is stale ({loc_info['age_hours']}h old) — run: bag refresh")
    if not tool_info["exists"]:
        warnings.append("Tool index missing — run: bag refresh")
    elif tool_info.get("corrupt"):
        warnings.append("Tool index is CORRUPT — run: bag refresh")
    elif tool_info.get("stale"):
        warnings.append(f"Tool index is stale ({tool_info['age_hours']}h old) — run: bag refresh")
    if fts_ok:
        if not fts_info["exists"]:
            warnings.append("SQLite FTS5 search.db not built yet — run: bag refresh")
        elif fts_info["corrupt"]:
            warnings.append("SQLite FTS5 search.db is CORRUPT — run: bag refresh")
        else:
            missing_tables = [t for t in ("loc_fts", "tool_fts") if t not in fts_info["tables"]]
            if missing_tables:
                warnings.append(
                    f"SQLite FTS5 search.db missing table(s): {', '.join(missing_tables)} — run: bag refresh"
                )
            if fts_stale:
                warnings.append("SQLite FTS5 search.db is older than JSON index(es) — run: bag refresh")
    if broken_links:
        warnings.append(f"{len(broken_links)} broken symlink(s) in tool directories")
    for d in disks:
        if d["warn"]:
            warnings.append(f"Disk {d['mount']} is {d['used_pct']}% full ({d['free_gb']} GB free)")
    offline = [r["host"] for r in fleet if not r.get("online")]
    if offline:
        warnings.append(f"Offline fleet host(s): {', '.join(offline)}")

    return {
        "healthy": len(warnings) == 0,
        "warnings": warnings,
        "locations_index": loc_info,
        "tools_index": tool_info,
        "fts5": fts_info,
        "broken_symlinks": broken_links,
        "disks": disks,
        "fleet": fleet,
    }
