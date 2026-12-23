"""Incremental AST & shell codemap generator (`bag map`).

Builds one ultra-compact `<name>.map` per repository showing per-file:
  - Module docstring (first line)
  - Extracted CLI flags & subcommands (via static AST, never executes -h)
  - Public function/class signatures
  - Static hazard tags ([ssh], [sudo], [rm], [flock], [paid-api], [live-write], [runs-on-h])

Incremental cache: `<name>.cache.json` tracks `(mtime_ns, size, summary)` per file.
Unchanged files are never re-parsed; deleted files drop out automatically.
Supports optional git post-commit / post-merge hook installation (`bag map --install-hooks`).
"""
from __future__ import annotations

import ast
import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import CACHE_DIR
from .tool_index import HELP_PY_RE, HELP_SH_RE, LIVE_WRITE_RE, MAIN_RE, PAID_API_RE

IGNORE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", "node_modules", "target",
    "venv", ".venv", "dist", "build", "out", ".mypy_cache", ".ruff_cache",
}
SCRIPT_EXTS = {".py", ".sh", ".bash"}
MAX_DEFS = 12
MAX_SH_FUNCS = 10
DOC_LEN = 90
HOOK_MARK = "# bag-of-tricks-map-hook"

HAZARD_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ssh", re.compile(r"\bssh\b")),
    ("sudo", re.compile(r"\bsudo\b")),
    ("rm", re.compile(r"\brm\s+-[a-z]*[rf]")),
    ("flock", re.compile(r"\bflock\b")),
    ("paid-api", PAID_API_RE),
    ("live-write", LIVE_WRITE_RE),
]
SH_FUNC_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_-]*)\s*\(\s*\)\s*\{", re.M)
SH_FLAG_RE = re.compile(r"(?:^|[\s(|])(--[a-z0-9][a-z0-9-]*|-[a-zA-Z])(?=[)\s|=:])")


def maps_dir(cache_dir: Path | None = None) -> Path:
    return (cache_dir or CACHE_DIR) / "maps"


def _fmt_args(fn_args: ast.arguments) -> str:
    names = [a.arg for a in fn_args.posonlyargs + fn_args.args if a.arg != "self"]
    if fn_args.vararg:
        names.append("*" + fn_args.vararg.arg)
    names.extend(a.arg for a in fn_args.kwonlyargs)
    if fn_args.kwarg:
        names.append("**" + fn_args.kwarg.arg)
    if len(names) > 5:
        return ", ".join(names[:5]) + ", ..."
    return ", ".join(names)


def _summarize_python(path: Path) -> dict[str, Any]:
    src = path.read_text(encoding="utf-8", errors="ignore")
    doc = ""
    defs: list[str] = []
    flags: list[str] = []
    subcmds: list[str] = []
    hazards: set[str] = set()

    try:
        tree = ast.parse(src)
        raw_doc = ast.get_docstring(tree) or ""
        if raw_doc:
            doc = raw_doc.strip().splitlines()[0].strip()[:DOC_LEN]
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
                defs.append(f"{node.name}({_fmt_args(node.args)})")
            elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                defs.append(f"class {node.name}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr == "add_argument":
                    for arg in node.args[:2]:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                            flags.append(arg.value)
                elif attr == "add_parser" and node.args:
                    a0 = node.args[0]
                    if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                        subcmds.append(a0.value)
    except SyntaxError:
        doc = "(syntax error during static parse)"

    if MAIN_RE.search(src) and not HELP_PY_RE.search(src):
        hazards.add("runs-on-h")
    for tag, rx in HAZARD_PATTERNS:
        if rx.search(src):
            hazards.add(tag)

    return {
        "kind": "py",
        "doc": doc,
        "defs": defs[:MAX_DEFS],
        "flags": sorted(set(flags))[:16],
        "subcmds": sorted(set(subcmds))[:12],
        "hazards": sorted(hazards),
    }


def _summarize_shell(path: Path) -> dict[str, Any]:
    src = path.read_text(encoding="utf-8", errors="ignore")
    doc = ""
    for ln in src.splitlines()[1:10]:
        s = ln.strip()
        if s.startswith("#") and len(s) > 2:
            doc = s.lstrip("#").strip()[:DOC_LEN]
            break
    funcs = [f"{m.group(1)}()" for m in SH_FUNC_RE.finditer(src)][:MAX_SH_FUNCS]
    flags = sorted(set(SH_FLAG_RE.findall(src)))[:12]
    hazards: set[str] = set()
    if not HELP_SH_RE.search(src) and len(src.splitlines()) > 4:
        hazards.add("runs-on-h")
    for tag, rx in HAZARD_PATTERNS:
        if rx.search(src):
            hazards.add(tag)
    return {
        "kind": "sh",
        "doc": doc,
        "defs": funcs,
        "flags": flags,
        "subcmds": [],
        "hazards": sorted(hazards),
    }


def build_repo_map(
    repo_dir: Path,
    *,
    name: str | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    root = repo_dir.resolve()
    repo_name = name or re.sub(r"[^A-Za-z0-9_.-]+", "_", root.name)
    out_dir = maps_dir(cache_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_file = out_dir / f"{repo_name}.cache.json"
    map_file = out_dir / f"{repo_name}.map"

    prev_files: dict[str, dict[str, Any]] = {}
    if cache_file.is_file():
        try:
            prev_files = json.loads(cache_file.read_text(encoding="utf-8")).get("files", {})
        except (OSError, ValueError):
            prev_files = {}

    cur_files: dict[str, dict[str, Any]] = {}
    parsed = 0
    cached = 0

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            fp = Path(dirpath) / fn
            if fp.suffix.lower() not in SCRIPT_EXTS:
                continue
            rel = str(fp.relative_to(root))
            try:
                st = fp.stat()
            except OSError:
                continue
            sig = [st.st_mtime_ns, st.st_size]
            old = prev_files.get(rel)
            if old and old.get("sig") == sig:
                cur_files[rel] = old
                cached += 1
                continue
            parsed += 1
            summary = _summarize_python(fp) if fp.suffix.lower() == ".py" else _summarize_shell(fp)
            cur_files[rel] = {"sig": sig, "summary": summary}

    # Format compact human + agent-readable .map
    lines = [
        f"# CODEMAP: {repo_name} ({root})",
        f"# Files: {len(cur_files)} (parsed: {parsed}, mtime-cached: {cached})",
        "",
    ]
    for rel in sorted(cur_files):
        s = cur_files[rel]["summary"]
        hz = " ".join(f"[{h}]" for h in s.get("hazards") or [])
        hz_str = f"  {hz}" if hz else ""
        lines.append(f"{rel}{hz_str}")
        if s.get("doc"):
            lines.append(f"  doc: {s['doc']}")
        if s.get("subcmds"):
            lines.append(f"  cmds: {', '.join(s['subcmds'])}")
        if s.get("flags"):
            lines.append(f"  flags: {' '.join(s['flags'])}")
        if s.get("defs"):
            lines.append(f"  defs: {', '.join(s['defs'])}")

    map_text = "\n".join(lines).rstrip() + "\n"
    tmp_cache = cache_file.with_suffix(".tmp")
    tmp_cache.write_text(json.dumps({"updated_at": int(time.time()), "root": str(root), "files": cur_files}, indent=2) + "\n", encoding="utf-8")
    tmp_cache.replace(cache_file)

    tmp_map = map_file.with_suffix(".tmp")
    tmp_map.write_text(map_text, encoding="utf-8")
    tmp_map.replace(map_file)

    return {
        "name": repo_name,
        "root": str(root),
        "map_file": str(map_file),
        "files_total": len(cur_files),
        "parsed": parsed,
        "cached": cached,
        "chars": len(map_text),
        "text": map_text,
    }


def resolve_git_hooks_dir(repo_dir: Path) -> Path | None:
    repo = repo_dir.resolve()
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--git-path", "hooks"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            hp = Path(proc.stdout.strip())
            if not hp.is_absolute():
                hp = (repo / hp).resolve()
            hp.mkdir(parents=True, exist_ok=True)
            return hp
    except (OSError, subprocess.TimeoutExpired):
        pass
    fallback = repo / ".git" / "hooks"
    return fallback if fallback.is_dir() else None


def install_git_hooks(repo_dir: Path, bag_cmd: str = "bag") -> list[str]:
    """Install lightweight background post-commit/post-merge hooks to keep the codemap fresh."""
    git_hooks = resolve_git_hooks_dir(repo_dir)
    if git_hooks is None:
        return []
    installed: list[str] = []
    snippet = f"\n{HOOK_MARK}\n({bag_cmd} map {str(repo_dir.resolve())!r} >/dev/null 2>&1 &)\n"
    for hook_name in ("post-commit", "post-merge"):
        hp = git_hooks / hook_name
        existing = hp.read_text(encoding="utf-8", errors="ignore") if hp.is_file() else "#!/usr/bin/env bash\n"
        if HOOK_MARK not in existing:
            if not existing.strip():
                existing = "#!/usr/bin/env bash\n"
            elif not existing.startswith("#!"):
                existing = "#!/usr/bin/env bash\n" + existing
            hp.write_text(existing.rstrip() + "\n" + snippet, encoding="utf-8")
            installed.append(str(hp))
        hp.chmod(hp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return installed
