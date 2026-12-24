"""Incremental codemap generator (`bag map`).

Builds one ultra-compact `<name>.map` per repository showing per-file:
  - Module docstring (first line)
  - Extracted CLI flags & subcommands (via static AST, never executes -h)
  - Public function/class signatures; for Rust, C, C++, assembly, JS and TS the public items by name
  - Static hazard tags ([ssh], [sudo], [rm], [flock], [paid-api], [live-write], [runs-on-h])

Incremental cache: `<name>.cache.json` tracks `(mtime_ns, size, summary)` per file.
Unchanged files are never re-parsed; deleted files drop out automatically.
Supports optional git post-commit / post-merge hook installation (`bag map --install-hooks`).
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shlex
import stat
import subprocess
import time
import warnings
from pathlib import Path
from typing import Any, Callable

from .config import get_cache_dir
from .languages import CODE_EXTS, EXT_LANG, language_of
from .safety import private_dir, read_capped, write_private
from .tool_index import HELP_SH_RE, LIVE_WRITE_RE, MAIN_RE, PAID_API_RE, python_handles_help

IGNORE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", "node_modules", "target",
    "venv", ".venv", "dist", "build", "out", ".mypy_cache", ".ruff_cache",
}
MAX_DEFS = 12
MAX_SH_FUNCS = 10
MAX_FLAGS = 16
MAX_SOURCE_BYTES = 2_000_000
SHELL_SHEBANG_RE = re.compile(r"^#!\s*(?:/usr/bin/env\s+)?(?:\S*/)?(?:ba|da|k|z)?sh\b")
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
SH_FLAG_RE = re.compile(r"(?:^|[\s(|])(--[a-z0-9][a-z0-9-]*|-[a-zA-Z])(?=[)\s|=:])")


CACHE_FORMAT = 2  # raise it when summaries change, so that unchanged files are read again


def maps_dir(cache_dir: Path | None = None) -> Path:
    return (cache_dir or get_cache_dir()) / "maps"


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


def _capped(items: list[str], limit: int) -> list[str]:
    """Cut a list and say so: a silent cap reads as "that is everything"."""
    if len(items) <= limit:
        return items
    return items[:limit] + [f"+{len(items) - limit} more"]


def _summarize_python(path: Path, max_defs: int = MAX_DEFS, *, root: Path | None = None) -> dict[str, Any]:
    src = read_capped(path, root=root, max_bytes=MAX_SOURCE_BYTES)
    doc = ""
    defs: list[str] = []
    flags: list[str] = []
    subcmds: list[str] = []
    hazards: set[str] = set()
    tree: ast.Module | None = None

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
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
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        tree = None
        doc = "(syntax error during static parse)"

    if MAIN_RE.search(src) and not python_handles_help(src, tree):
        hazards.add("runs-on-h")
    for tag, rx in HAZARD_PATTERNS:
        if rx.search(src):
            hazards.add(tag)

    return {
        "kind": "py",
        "doc": doc,
        "defs": _capped(defs, max_defs),
        "flags": _capped(sorted(set(flags)), MAX_FLAGS),
        "subcmds": _capped(sorted(set(subcmds)), 12),
        "hazards": sorted(hazards),
    }


def _summarize_shell(path: Path, max_defs: int = MAX_SH_FUNCS, *, root: Path | None = None) -> dict[str, Any]:
    src = read_capped(path, root=root, max_bytes=MAX_SOURCE_BYTES)
    doc = ""
    for ln in src.splitlines()[1:10]:
        s = ln.strip()
        if s.startswith("#") and len(s) > 2:
            doc = s.lstrip("#").strip()[:DOC_LEN]
            break
    funcs = _capped(public_items(src, "shell"), max_defs)
    flags = _capped(sorted(set(SH_FLAG_RE.findall(src))), 12)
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


def public_items(src: str, lang: str) -> list[str]:
    """What a file offers to others, by name: `parse()`, `struct Url`."""
    from .slicer import source_symbols

    lines = src.split("\n")
    exports = lang in ("js", "ts", "tsx") and re.search(r"^\s*export\b", src, re.M)
    out: dict[str, None] = {}
    for sym in source_symbols(src, lang):
        name, kind = sym["name"], sym["kind"]
        head = " ".join(lines[sym["start"] - 1:sym["line"]])
        if lang == "rust":
            public = "#[macro_export]" in head if kind == "macro" else kind != "impl" and re.match(r"\s*pub\b(?!\s*\()", lines[sym["line"] - 1])
        elif lang == "asm":
            if re.search(r"[\\%]", name):  # put together by a macro
                continue
            public = kind in ("func", "macro") or re.search(rf"\.glob[a]?l\s+{re.escape(name)}\b", src)
        elif lang in ("c", "cpp"):
            public = kind not in ("macro", "var") and not re.search(r"\bstatic\b", head)
        elif lang == "shell":
            public = True
        else:  # without any export (a script, CommonJS): what stands at the left margin
            public = re.match(r"\s*export\b", head) if exports else not head[:1].isspace()
        if public and ("." not in name or lang in ("asm", "shell")):
            is_function = kind in ("fn", "func", "decl") and not name.endswith(")")  # VG_(name) already reads as one
            out[f"{name}()" if is_function else name if name.endswith(")") else f"{kind} {name}"] = None
    return list(out)


def _summarize_code(path: Path, max_defs: int = MAX_DEFS, *, root: Path | None = None) -> dict[str, Any]:
    src = read_capped(path, root=root, max_bytes=MAX_SOURCE_BYTES)
    lang = language_of(path, src) or "c"
    doc = re.search(r"^//!\s*(?:#+\s*)?(\S.*)", src[:4000], re.M) if lang == "rust" else None
    return {
        "kind": lang,
        "doc": doc[1].strip()[:DOC_LEN] if doc else "",
        "defs": _capped(public_items(src, lang), max_defs),
        "flags": [],
        "subcmds": [],
        "hazards": [],
    }


def _summarizer(path: Path) -> Callable[..., dict[str, Any]] | None:
    """What summarizes this file, or None when it does not belong in a map."""
    suffix = path.suffix.lower()
    if suffix == ".py":
        return _summarize_python
    if suffix not in CODE_EXTS or suffix in (".pyi", ".pyw") or path.name.endswith((".min.js", ".min.mjs")):
        return None
    return _summarize_shell if EXT_LANG[suffix] == "shell" else _summarize_code


def _format_entry(rel: str, s: dict[str, Any]) -> list[str]:
    hz = " ".join(f"[{h}]" for h in s.get("hazards") or [])
    out = [f"{rel}  {hz}" if hz else rel]
    if s.get("doc"):
        out.append(f"  doc: {s['doc']}")
    if s.get("subcmds"):
        out.append(f"  cmds: {', '.join(s['subcmds'])}")
    if s.get("flags"):
        out.append(f"  flags: {' '.join(s['flags'])}")
    if s.get("defs"):
        out.append(f"  defs: {', '.join(s['defs'])}")
    return out


def _map_single_file(path: Path) -> dict[str, Any]:
    """Map one file: every public def is listed, nothing is cached or written."""
    summarize = _summarizer(path)
    if summarize is None:
        raise ValueError(f"{path}: not a source file bag can map; use `bag outline` or `bag grep`")
    try:
        summary = summarize(path, max_defs=10_000)
    except OSError as exc:
        raise ValueError(f"{path}: cannot read ({exc.strerror or exc})") from exc
    text = "\n".join([f"# CODEMAP: {path.name} ({path})", *_format_entry(path.name, summary)]) + "\n"
    return {"name": path.name, "root": str(path), "map_file": "", "files_total": 1,
            "parsed": 1, "cached": 0, "chars": len(text), "text": text}


def cache_name(root: Path, name: str | None = None) -> str:
    """File-safe cache key. Without --name, the path hash keeps `a/scripts` and `b/scripts` apart."""
    if name:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip(".")
        if not safe:
            raise ValueError(f"bad map name: {name!r}")
        return safe
    base = re.sub(r"[^A-Za-z0-9_.-]+", "_", root.name).strip(".") or "root"
    return f"{base}-{hashlib.sha1(str(root).encode('utf-8', 'surrogateescape')).hexdigest()[:8]}"


def build_repo_map(
    repo_dir: Path,
    *,
    name: str | None = None,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    from .syms_tree import parser_version

    root = repo_dir.resolve()
    if root.is_file():
        return _map_single_file(root)
    if not root.is_dir():
        raise FileNotFoundError(str(repo_dir))
    repo_name = cache_name(root, name)
    out_dir = private_dir(maps_dir(cache_dir))
    cache_file = out_dir / f"{repo_name}.cache.json"
    map_file = out_dir / f"{repo_name}.map"

    prev_files: dict[str, dict[str, Any]] = {}
    parser = parser_version()  # with another parser, or without one, the same source can give other symbols
    same_parser = False
    if cache_file.is_file():
        try:
            prev = json.loads(cache_file.read_text(encoding="utf-8"))
            prev_files = prev.get("files", {}) if prev.get("format") == CACHE_FORMAT else {}
            same_parser = prev.get("parser") == parser
            if not isinstance(prev_files, dict):
                prev_files = {}
        except (OSError, ValueError, AttributeError):
            prev_files = {}

    cur_files: dict[str, dict[str, Any]] = {}
    parsed = 0
    cached = 0

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS and not d.startswith("."))
        for fn in sorted(filenames):
            fp = Path(dirpath) / fn
            summarize = _summarizer(fp)
            if summarize is None:
                continue
            rel = str(fp.relative_to(root))
            try:
                st = fp.stat()
            except OSError:
                continue
            sig = [st.st_mtime_ns, st.st_size]
            old = prev_files.get(rel)
            if old and old.get("sig") == sig and (same_parser or summarize is _summarize_python):
                cur_files[rel] = old
                cached += 1
                continue
            parsed += 1
            try:
                summary = summarize(fp, root=root)
            except OSError:
                # One unreadable file (permissions, a symlink out of the repo, a device) must not kill the map.
                summary = {"kind": "?", "doc": "(unreadable)", "defs": [], "flags": [], "subcmds": [], "hazards": []}
            cur_files[rel] = {"sig": sig, "summary": summary}

    # Format compact human + agent-readable .map
    lines = [
        f"# CODEMAP: {repo_name} ({root})",
        f"# Files: {len(cur_files)} (parsed: {parsed}, mtime-cached: {cached})",
        "",
    ]
    for rel in sorted(cur_files):
        lines.extend(_format_entry(rel, cur_files[rel]["summary"]))

    map_text = "\n".join(lines).rstrip() + "\n"
    # Nothing re-parsed and nothing added or removed: the files on disk are already right.
    unchanged = parsed == 0 and cur_files.keys() == prev_files.keys() and map_file.is_file()
    if not unchanged:
        write_private(cache_file, json.dumps({"format": CACHE_FORMAT, "parser": parser, "updated_at": int(time.time()), "root": str(root), "files": cur_files},
                                             separators=(",", ":")) + "\n")
        write_private(map_file, map_text)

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
        # Not git_cmd(): it hides core.hooksPath, the setting asked for here. rev-parse runs no programs.
        proc = subprocess.run(
            ["git", "-c", "safe.bareRepository=explicit", "-C", str(repo), "rev-parse", "--git-path", "hooks"],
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


def add_hook_snippet(hook: Path, marker: str, snippet: str) -> tuple[bool, str | None]:
    """Put a shell snippet at the top of a git hook, once.

    Returns (changed, problem). A hook that is a symlink, not a regular file, or not a
    shell script is left alone and named in `problem`: writing bash into a Python hook
    breaks every commit, and writing through a symlink edits someone else's file.
    The snippet goes right after the shebang and `set -...` lines so an early `exit`
    further down cannot skip it. The first edit of an existing hook keeps `<hook>.bag-bak`.
    """
    body = snippet.strip("\n") + "\n"
    if hook.is_symlink():
        return False, f"{hook.name}: is a symlink, not edited (add the snippet to its target by hand)"
    if not hook.exists():
        hook.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        hook.chmod(0o755)
        return True, None
    if not hook.is_file():
        return False, f"{hook.name}: not a regular file, not edited"
    try:
        existing = hook.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False, f"{hook.name}: unreadable or binary hook, not edited"
    if marker in existing:
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return False, None
    lines = existing.splitlines(keepends=True)
    if existing.strip() and lines[0].startswith("#!") and not SHELL_SHEBANG_RE.match(lines[0]):
        first = lines[0].strip()[:60]
        return False, f"{hook.name}: not a shell script ({first!r}), not edited"
    if not existing.strip():
        new_text = "#!/usr/bin/env bash\n" + body
    else:
        if not lines[0].startswith("#!"):  # git runs a hook with no shebang through sh
            lines.insert(0, "#!/usr/bin/env bash\n")
        at = 1
        while at < len(lines) and (lines[at].lstrip().startswith("set -") or not lines[at].strip()):
            at += 1
        head = "".join(lines[:at])
        if not head.endswith("\n"):
            head += "\n"
        new_text = head + body + "".join(lines[at:])
        backup = hook.with_name(hook.name + ".bag-bak")
        if not backup.exists():
            backup.write_bytes(existing.encode("utf-8"))
    hook.write_text(new_text, encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return True, None


def install_git_hooks(repo_dir: Path, bag_cmd: str = "bag", problems: list[str] | None = None) -> list[str]:
    """Install lightweight background post-commit/post-merge hooks to keep the codemap fresh."""
    git_hooks = resolve_git_hooks_dir(repo_dir)
    if git_hooks is None:
        return []
    installed: list[str] = []
    snippet = f"{HOOK_MARK}\n({shlex.quote(bag_cmd)} map {shlex.quote(str(repo_dir.resolve()))} >/dev/null 2>&1 &)\n"
    for hook_name in ("post-commit", "post-merge"):
        hp = git_hooks / hook_name
        changed, problem = add_hook_snippet(hp, HOOK_MARK, snippet)
        if changed:
            installed.append(str(hp))
        if problem and problems is not None:
            problems.append(problem)
    return installed
