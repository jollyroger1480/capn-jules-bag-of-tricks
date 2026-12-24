"""Compact content search (`bag grep`).

One call answers "where is this text, and inside which function": hits are
grouped per file, lines are trimmed, each file and the whole answer are capped
with an explicit "+N more" count, and hits in source files name their enclosing
symbol so the next step can be `bag slice <file> <symbol>`.

Uses ripgrep when present (respects .gitignore), else a pure-Python walk.
Secret-bearing files (.env, keys) are never searched.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .languages import CODE_EXTS
from .repo_map import IGNORE_DIRS
from .safety import SECRET_GLOBS, is_secret_name, redact, strip_control
from .slicer import list_symbols

MAX_LINE = 120
MAX_FILE_BYTES = 2_000_000
RG_TIMEOUT = 30


_is_secret_name = is_secret_name  # other modules import both names from here


def _refuse_secret(root: Path) -> None:
    """The walk filters skip secret files, but a path named on the command line bypasses them."""
    if root.is_file() and (_is_secret_name(root.name) or _is_secret_name(root.resolve().name)):
        raise ValueError(f"refusing to search secret file: {strip_control(str(root))}")


def _show_name(name: str) -> str:
    """A file name safe to print: one line, no escapes, no undecodable bytes."""
    name = os.fsencode(name).decode("utf-8", errors="replace")
    return strip_control(name).replace("\n", " ")


def _show_text(text: str, rx: re.Pattern[str]) -> str:
    # Redact before trimming: a token cut in half no longer matches its pattern.
    return _trim(redact(strip_control(text).strip()), rx)


def _trim(text: str, rx: re.Pattern[str] | None = None) -> str:
    """Trim to MAX_LINE, keeping the match in view on a long line."""
    text = text.strip()
    if len(text) <= MAX_LINE:
        return text
    m = rx.search(text) if rx else None
    if not m or m.end() <= MAX_LINE - 1:
        return text[: MAX_LINE - 1] + "…"
    start = max(0, min(m.start() - MAX_LINE // 3, len(text) - MAX_LINE + 2))
    chunk = text[start : start + MAX_LINE - 2]
    return "…" + chunk + ("…" if start + len(chunk) < len(text) else "")


def _rg_hits(rx_src: str, root: Path, *, ignore_case: bool, fixed: bool, globs: list[str]) -> list[tuple[str, int, str]] | None:
    rg = shutil.which("rg")
    if not rg:
        return None
    cmd = [rg, "--no-heading", "--with-filename", "--line-number", "--null", "--color", "never", "--no-messages",
           "--max-columns", "2000", "--max-filesize", f"{MAX_FILE_BYTES}"]
    if ignore_case:
        cmd.append("--ignore-case")
    if fixed:
        cmd.append("--fixed-strings")
    for g in globs:
        cmd += ["--glob", g]
    for g in SECRET_GLOBS:
        cmd += ["--glob", f"!{g}"]
    cmd += ["-e", rx_src, "--", str(root)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=RG_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode not in (0, 1):
        return None
    hits: list[tuple[str, int, str]] = []
    for raw in proc.stdout.split(b"\n"):
        path_b, sep, rest = raw.partition(b"\0")
        if not sep:
            continue
        num_b, sep, text_b = rest.partition(b":")
        if not sep or not num_b.isdigit():
            continue
        path = os.fsdecode(path_b)
        if path != str(root) and _is_secret_name(os.path.basename(path)):
            continue  # rg globs are case-sensitive and miss backup copies (.env.bak~)
        hits.append((path, int(num_b), text_b.decode("utf-8", errors="replace")))
    return hits


def _py_hits(rx: re.Pattern[str], root: Path, globs: list[str]) -> list[tuple[str, int, str]]:
    from fnmatch import fnmatch

    def wanted(fp: Path) -> bool:
        if _is_secret_name(fp.name):
            return False
        return not globs or any(fnmatch(fp.name, g) or fnmatch(str(fp), g) for g in globs)

    if root.is_file():
        files = [root] if wanted(root) else []
    else:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORE_DIRS and not d.startswith("."))
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                # Like rg: no symlinks (one may point at a secret file), no pipes or devices.
                if wanted(fp) and not fp.is_symlink() and fp.is_file():
                    files.append(fp)
    hits: list[tuple[str, int, str]] = []
    for fp in files:
        try:
            if fp.stat().st_size > MAX_FILE_BYTES:
                continue
            with fp.open("rb") as fh:
                if b"\0" in fh.read(4096):
                    continue
            with fp.open(encoding="utf-8", errors="replace") as fh:
                for num, line in enumerate(fh, 1):
                    if rx.search(line):
                        hits.append((str(fp), num, line.rstrip("\n")))
        except OSError:
            continue
    return hits


def _symbols(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() not in CODE_EXTS:
        return []
    try:
        return list_symbols(path)
    except Exception:  # a parse failure must never cost the search result
        return []


def _enclosing(syms: list[dict[str, Any]], line_nums: list[int]) -> dict[int, str]:
    out: dict[int, str] = {}
    for num in line_nums:
        best = None
        for s in syms:
            if s["kind"] != "decl" and s["start"] <= num <= s["end"] and (best is None or s["start"] >= best["start"]):
                best = s
        if best:
            out[num] = best["name"]
    return out


def compact_grep(
    pattern: str,
    root: Path = Path("."),
    *,
    ignore_case: bool = False,
    fixed: bool = False,
    globs: list[str] | None = None,
    limit: int = 40,
    per_file: int = 6,
    symbols: bool = True,
    engine: str = "auto",
) -> dict[str, Any]:
    """Search `root` (dir or file) and return grouped, capped hits plus a text rendering."""
    globs = list(globs or [])
    root = Path(root)
    if not root.exists():
        raise FileNotFoundError(str(root))
    _refuse_secret(root)
    try:
        rx = re.compile(re.escape(pattern) if fixed else pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as exc:
        raise ValueError(f"bad pattern: {exc}") from exc

    hits = None
    used = "python"
    if engine in ("auto", "rg"):
        hits = _rg_hits(pattern, root, ignore_case=ignore_case, fixed=fixed, globs=globs)
        if hits is not None:
            used = "rg"
    if hits is None:
        hits = _py_hits(rx, root, globs)

    by_file: dict[str, list[tuple[int, str]]] = {}
    for path, num, text in hits:
        by_file.setdefault(path, []).append((num, text))
    # Source files before data dumps, then most-hit first: that is usually the file wanted.
    order = sorted(by_file, key=lambda p: (Path(p).suffix.lower() not in CODE_EXTS, -len(by_file[p]), p))

    base = root if root.is_dir() else root.parent
    files_out: list[dict[str, Any]] = []
    shown = 0
    seen_text: set[str] = set()
    same_as_shown = 0
    for path in order:
        if shown >= limit:
            break
        rows = by_file[path][: min(per_file, limit - shown)]
        texts = {t.strip() for _, t in by_file[path]}
        if texts <= seen_text:  # a copy of lines already shown (generated or vendored duplicates)
            same_as_shown += 1
            continue
        seen_text |= texts
        names = _enclosing(_symbols(Path(path)), [n for n, _ in rows]) if symbols else {}
        try:
            rel = os.path.relpath(path, base)
        except ValueError:
            rel = path
        files_out.append({
            "file": rel if not rel.startswith("..") else path,
            "hits": len(by_file[path]),
            "lines": [{"line": n, "text": _show_text(t, rx), **({"in": names[n]} if n in names else {})} for n, t in rows],
        })
        shown += len(rows)

    total = len(hits)
    lines = [f"# {total} hit{'s' if total != 1 else ''} in {len(by_file)} file{'s' if len(by_file) != 1 else ''} for {pattern!r}"
             + (f" (showing {shown})" if shown < total else "")]
    for f in files_out:
        lines.append(f"{_show_name(f['file'])} ({f['hits']})")
        last = None
        for ln in f["lines"]:
            sym = ln.get("in")
            if sym and sym != last:
                lines.append(f"  [{sym}]")
            last = sym
            lines.append(f"  {ln['line']}: {ln['text']}")
        if f["hits"] > len(f["lines"]):
            lines.append(f"  +{f['hits'] - len(f['lines'])} more")
    if same_as_shown:
        lines.append(f"+{same_as_shown} file{'s' if same_as_shown != 1 else ''} repeating lines shown above")
    hidden_files = len(by_file) - len(files_out) - same_as_shown
    if hidden_files > 0:
        lines.append(f"+{hidden_files} more file{'s' if hidden_files != 1 else ''} (raise -n or narrow the pattern)")
    return {
        "pattern": pattern,
        "engine": used,
        "total_hits": total,
        "total_files": len(by_file),
        "shown": shown,
        "duplicate_files": same_as_shown,
        "raw_tokens": sum(len(p) + len(t) + 6 for p, _, t in hits) // 4,  # what plain grep -rn prints
        "files": files_out,
        "text": "\n".join(lines) + "\n",
    }
