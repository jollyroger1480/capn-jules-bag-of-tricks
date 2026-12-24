"""AST-aware smart git diff (`bag diff`).

Runs `git diff` (or `--cached` for `--staged`), filters out binaries, lockfiles,
minified bundles, and generated source maps, maps the hunk line ranges of source
files to enclosing symbols via `slicer.list_symbols()`, and caps rendered output cleanly
to a token budget with an explicit truncation footer and savings ratio.
"""
from __future__ import annotations

from bisect import bisect_right
import heapq
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from .languages import CODE_EXTS
from .safety import git_cmd, inside, is_secret_name, redact, strip_control
from .slicer import list_symbols

DEFAULT_MAX_TOKENS = 1200

LOCKFILES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "cargo.lock",
    "poetry.lock",
    "uv.lock",
}
LOCKFILES_LOWER = {name.lower() for name in LOCKFILES}

# Merge diffs use one more "@" and one more prefix column per extra parent.
HUNK_RE = re.compile(r"^(@@+) (?:-\d+(?:,\d+)? )+\+(\d+)(?:,(\d+))? \1")
DIFF_HEADER_RE = re.compile(r"^diff --git a/(.*?) b/(.*?)$")
COMBINED_HEADER_RE = re.compile(r"^diff --(?:cc|combined) (.*)$")
FILE_HEADERS = ("diff --git ", "diff --cc ", "diff --combined ")
QUOTED_RE = re.compile(rb"\\([0-7]{3}|.)", re.S)
QUOTED_CHARS = {b"a": b"\a", b"b": b"\b", b"t": b"\t", b"n": b"\n", b"v": b"\v", b"f": b"\f", b"r": b"\r"}
DIFF_OPTS = ("-c", "core.quotepath=off", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false")


def _header_path(raw: str) -> str:
    """Path from a git header line; git C-quotes names holding quotes, backslashes or control bytes."""
    raw = raw.rstrip("\t")
    if len(raw) < 2 or not (raw.startswith('"') and raw.endswith('"')):
        return raw

    def _unescape(m: re.Match[bytes]) -> bytes:
        tok = m.group(1)
        return bytes([int(tok, 8) & 0xFF]) if len(tok) == 3 else QUOTED_CHARS.get(tok, tok)

    return QUOTED_RE.sub(_unescape, raw[1:-1].encode("utf-8")).decode("utf-8", errors="replace")


def _one_line(text: str) -> str:
    return strip_control(text).replace("\n", " ")


def _redact_diff(text: str) -> str:
    """Redact line by line past the +/- columns, which would hide `+API_TOKEN=...` from `^` patterns."""
    out: list[str] = []
    for ln in strip_control(text).split("\n"):
        cut = len(ln) - len(ln.lstrip(" +-"))
        out.append(ln[:cut] + redact(ln[cut:]))
    return redact("\n".join(out))


def _skip_reason(rel_path: str, is_binary: bool) -> str | None:
    if is_binary:
        return "binary"
    name = Path(rel_path).name.lower()
    if name in LOCKFILES_LOWER:
        return "lockfile"
    if name.endswith(".min.js") or name.endswith(".min.css"):
        return "minified"
    if name.endswith(".map"):
        return "sourcemap"
    return None


def _split_file_diffs(raw_diff: str) -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    cur_lines: list[str] = []
    cur_path = ""

    def _flush() -> None:
        nonlocal cur_lines, cur_path
        if not cur_lines:
            return
        old_p = ""
        new_p = ""
        is_binary = False
        for ln in cur_lines[1:]:
            if ln.startswith("@@"):
                break  # past the header, "--- a/x" is file content
            if ln.startswith(("--- ", "rename from ")):
                old_p = _side_path(ln, "--- ", "a/")
            elif ln.startswith(("+++ ", "rename to ")):
                new_p = _side_path(ln, "+++ ", "b/")
            elif ln.startswith("Binary files ") or ln.startswith("Binary patch") or ln == "GIT binary patch":
                is_binary = True
        path = new_p or old_p or cur_path
        sections.append({"path": path, "old_path": old_p or path, "lines": cur_lines, "binary": is_binary})
        cur_lines = []
        cur_path = ""

    # Not splitlines(): a lone CR or form feed inside a changed line is not a new diff line.
    for ln in raw_diff.removesuffix("\n").split("\n"):
        if ln.startswith(FILE_HEADERS):
            _flush()
            cur_path = _diff_line_path(ln)
            cur_lines = [ln]
        elif cur_lines:
            cur_lines.append(ln)
    _flush()
    return sections


def _side_path(ln: str, marker: str, prefix: str) -> str:
    if not ln.startswith(marker):  # "rename from X" / "rename to X" carry no a/ b/ prefix
        return _header_path(ln.split(" ", 2)[2])
    path = _header_path(ln[len(marker):])
    return "" if path == "/dev/null" else path.removeprefix(prefix)


def _diff_line_path(ln: str) -> str:
    m = COMBINED_HEADER_RE.match(ln)
    if m:
        return _header_path(m.group(1))
    m = DIFF_HEADER_RE.match(ln)
    if m:
        return m.group(2)
    m = re.search(r' ("b/(?:[^"\\]|\\.)*")$', ln)
    return _header_path(m.group(1)).removeprefix("b/") if m else ""


def _build_symbol_index(syms: list[dict[str, Any]]) -> tuple[list[int], list[tuple[int, int, str]]]:
    """Build non-overlapping sorted segments picking the smallest enclosing span."""
    valid = [s for s in syms if s["start"] <= s["end"]]
    if not valid:
        return [], []
    by_start = sorted(valid, key=lambda s: (s["start"], s["end"] - s["start"], -s["start"]))
    events = sorted({s["start"] for s in by_start} | {s["end"] + 1 for s in by_start})
    heap: list[tuple[int, int, str, int]] = []
    starts: list[int] = []
    segments: list[tuple[int, int, str]] = []
    i = 0
    n = len(by_start)
    for pos_idx in range(len(events) - 1):
        pos = events[pos_idx]
        nxt = events[pos_idx + 1]
        while i < n and by_start[i]["start"] <= pos:
            s = by_start[i]
            heapq.heappush(heap, (s["end"] - s["start"], -s["start"], s["name"], s["end"]))
            i += 1
        while heap and heap[0][3] < pos:
            heapq.heappop(heap)
        if heap:
            name = heap[0][2]
            if segments and segments[-1][2] == name and segments[-1][1] + 1 == pos:
                segments[-1] = (segments[-1][0], nxt - 1, name)
            else:
                starts.append(pos)
                segments.append((pos, nxt - 1, name))
    return starts, segments


def _enclosing_symbol(
    syms: list[dict[str, Any]],
    lineno: int,
    *,
    index: tuple[list[int], list[tuple[int, int, str]]] | None = None,
) -> str | None:
    starts, segments = index if index is not None else _build_symbol_index(syms)
    if not starts:
        return None
    idx = bisect_right(starts, lineno) - 1
    if idx < 0:
        return None
    seg_start, seg_end, name = segments[idx]
    return name if seg_start <= lineno <= seg_end else None


def _new_side_symbols(repo: Path, rel: str, staged: bool) -> list[dict[str, Any]]:
    """Symbols of the file the diff's new line numbers refer to: the index copy when staged."""
    if not staged:
        fp = repo / rel
        return list_symbols(fp) if fp.is_file() and inside(fp, repo) else []
    try:
        proc = subprocess.run(git_cmd(repo, "cat-file", "blob", f":{rel}"), capture_output=True, timeout=8)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    with tempfile.TemporaryDirectory(prefix="bag-diff-") as td:
        fp = Path(td) / f"index{Path(rel).suffix}"
        fp.write_bytes(proc.stdout)
        return list_symbols(fp)


def _analyze_section(repo: Path, sec: dict[str, Any], *, staged: bool = False) -> tuple[list[dict[str, Any]], int, int]:
    rel = sec["path"]
    lines = sec["lines"]
    syms = _new_side_symbols(repo, rel, staged) if Path(rel).suffix.lower() in CODE_EXTS else []
    sym_index = _build_symbol_index(syms) if syms else ([], [])

    per_sym: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    total_add = 0
    total_del = 0
    new_ln = 0
    cols = 0  # prefix columns: 1 for a plain diff, one per parent for a merge diff

    for ln in lines:
        hm = HUNK_RE.match(ln)
        if hm:
            cols = len(hm.group(1)) - 1
            # "+N,0" names the line before the gap, not the line at it.
            new_ln = int(hm.group(2)) + (1 if hm.group(3) == "0" else 0)
            continue
        if not cols or not ln or ln.startswith("\\"):
            continue
        prefix = ln[:cols]
        if "+" in prefix:
            total_add += 1
            sym = _enclosing_symbol(syms, new_ln, index=sym_index) if syms else None
            per_sym[sym or ""][0] += 1
            new_ln += 1
        elif "-" in prefix:
            total_del += 1
            # Symbols come from the new file, so a deleted line is looked up where it used to
            # sit in the new file. An indented line cut from the end of a block is the block's.
            sym = _enclosing_symbol(syms, new_ln, index=sym_index) if syms else None
            if sym is None and syms and ln[cols:cols + 1] in (" ", "\t"):
                sym = _enclosing_symbol(syms, new_ln - 1, index=sym_index)
            per_sym[sym or ""][1] += 1
        else:
            new_ln += 1

    entries: list[dict[str, Any]] = []
    if per_sym:
        for sym, (add, rem) in per_sym.items():
            entries.append({"file": rel, "symbol": sym or None, "added": add, "removed": rem})
    else:
        entries.append({"file": rel, "symbol": None, "added": total_add, "removed": total_del})
    return entries, total_add, total_del


def _error_result(root: Path, base: str | None, staged: bool, error: str) -> dict[str, Any]:
    return {
        "repo": str(root),
        "base": base,
        "staged": staged,
        "error": error,
        "raw_tokens": 0,
        "smart_tokens": 0,
        "saved_pct": 0.0,
        "files_changed": 0,
        "skipped_files": [],
        "symbols": [],
        "summary_lines": [],
        "truncated": False,
        "text": "",
    }


def _toplevel(root: Path) -> Path:
    """Diff paths are relative to the work tree root, not to the directory we run in."""
    try:
        proc = subprocess.run(git_cmd(root, "rev-parse", "--show-toplevel"), capture_output=True, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return root
    top = os.fsdecode(proc.stdout).removesuffix("\n")
    return Path(top) if proc.returncode == 0 and top else root


def smart_diff(
    repo_dir: Path,
    *,
    base: str | None = None,
    staged: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    root = repo_dir.resolve()
    if base and base.startswith("-"):
        return _error_result(root, base, staged, f"bad base {base!r}: a revision cannot start with '-'")
    cmd = git_cmd(root, *DIFF_OPTS, "diff", "--no-color", "--no-relative",
                  "--src-prefix=a/", "--dst-prefix=b/")
    if staged:
        cmd.append("--cached")
    if base:
        cmd += ["--end-of-options", base]

    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _error_result(root, base, staged, str(exc))
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip() or f"git diff exited {proc.returncode}"
        return _error_result(root, base, staged, err)

    # Bytes, then decode: text mode would raise on Latin-1 files and rewrite CR line endings.
    raw_diff = proc.stdout.decode("utf-8", errors="replace")
    return summarize_raw_diff(raw_diff, root, base=base, staged=staged, max_tokens=max_tokens, top=_toplevel(root))


def summarize_raw_diff(
    raw_diff: str,
    repo_dir: Path,
    *,
    base: str | None = None,
    staged: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    top: Path | None = None,
) -> dict[str, Any]:
    """Filter, annotate with symbols, and cap an already-captured unified diff.

    `top` is the directory the diff paths are relative to (default: `repo_dir`).
    """
    root = repo_dir.resolve()
    raw_tokens = max(1, (len(raw_diff) + 3) // 4) if raw_diff.strip() else 0

    if not raw_diff.strip():
        return {
            "repo": str(root),
            "base": base,
            "staged": staged,
            "raw_tokens": 0,
            "smart_tokens": 0,
            "saved_pct": 0.0,
            "files_changed": 0,
            "skipped_files": [],
            "symbols": [],
            "summary_lines": [],
            "truncated": False,
            "text": "# bag diff: no changes\n",
        }

    sections = _split_file_diffs(raw_diff)
    skipped: list[dict[str, str]] = []
    kept_blocks: list[str] = []
    symbol_entries: list[dict[str, Any]] = []
    summary_lines: list[str] = []

    for sec in sections:
        reason = _skip_reason(sec["path"], sec["binary"])
        if reason is not None:
            skipped.append({"file": sec["path"], "reason": reason})
            continue
        entries, _, _ = _analyze_section(top or root, sec, staged=staged)
        symbol_entries.extend(entries)
        shown_name = _one_line(sec["path"])
        for e in entries:
            if e["symbol"]:
                summary_lines.append(f"{shown_name}: {e['symbol']} (+{e['added']}/-{e['removed']})")
            else:
                summary_lines.append(f"{shown_name} (+{e['added']}/-{e['removed']})")
        body_lines = sec["lines"]
        if any(is_secret_name(Path(p).name) for p in (sec["path"], sec["old_path"])):
            first_hunk = next((i for i, ln in enumerate(body_lines) if ln.startswith("@@")), len(body_lines))
            body_lines = [*body_lines[:first_hunk], "[body omitted: secret file]"]
        kept_blocks.append("\n".join(body_lines))

    kept_count = len(kept_blocks)
    head_parts = [f"# bag diff: {kept_count} file(s) shown"]
    if skipped:
        head_parts.append(f"{len(skipped)} skipped")
    if base:
        head_parts.append(f"base={base}")
    if staged:
        head_parts.append("staged")
    header_lines = [" | ".join(head_parts)]
    if skipped:
        sk_preview = ", ".join(f"{_one_line(s['file'])} ({s['reason']})" for s in skipped[:8])
        if len(skipped) > 8:
            sk_preview += f", +{len(skipped) - 8} more"
        header_lines.append(f"# skipped: {sk_preview}")
    for sl in summary_lines:
        header_lines.append(f"#   {sl}")

    header = "\n".join(header_lines) + "\n"
    body = ("\n".join(kept_blocks) + "\n") if kept_blocks else ""
    combined = header + ("\n" + body if body else "")

    max_chars = max(120, max_tokens * 4)
    truncated = False
    if len(combined) > max_chars:
        truncated = True
        reserve = 110
        budget = max(0, max_chars - reserve)
        cut_lines: list[str] = []
        used = 0
        # Keep `#` summary header lines intact before consuming budget on diff body lines.
        all_header_lines = header.removesuffix("\n").split("\n")
        body_lines = body.removesuffix("\n").split("\n") if body else []
        for ln in all_header_lines:
            cost = len(ln) + 1
            if used + cost > budget and cut_lines:
                break
            if not cut_lines and cost > budget:
                cut_lines.append(ln[:budget])
                used = len(cut_lines[0])
                break
            cut_lines.append(ln)
            used += cost
        else:
            if body_lines and used + 1 + len(body_lines[0]) + 1 <= budget:
                cut_lines.append("")
                used += 1
                for ln in body_lines:
                    cost = len(ln) + 1
                    if used + cost > budget:
                        break
                    cut_lines.append(ln)
                    used += cost
        kept_txt = "\n".join(cut_lines).rstrip() + "\n"
        omitted_chars = max(0, len(combined) - len(kept_txt))
        omitted_tokens = max(1, (omitted_chars + 3) // 4) if omitted_chars else 0
        prelim_tokens = max(1, (len(kept_txt) + 3) // 4)
        saved_est = round(max(0.0, (1.0 - prelim_tokens / max(1, raw_tokens)) * 100.0), 1)
        footer = (
            f"\n... [truncated: {omitted_chars:,} chars (~{omitted_tokens:,} tokens) omitted; "
            f"{raw_tokens:,} -> ~{prelim_tokens:,} tokens, {saved_est}% saved]\n"
        )
        # Whole lines are kept, so no secret was cut short. The footer is added after redacting:
        # a private key cut off by the limit is masked to the end of the text.
        rendered = _redact_diff(kept_txt) + footer
    else:
        rendered = _redact_diff(combined)

    smart_tokens = max(1, (len(rendered) + 3) // 4)
    saved_pct = round(max(0.0, (1.0 - smart_tokens / max(1, raw_tokens)) * 100.0), 1)

    return {
        "repo": str(root),
        "base": base,
        "staged": staged,
        "raw_tokens": raw_tokens,
        "smart_tokens": smart_tokens,
        "saved_pct": saved_pct,
        "files_changed": kept_count,
        "skipped_files": skipped,
        "symbols": symbol_entries,
        "summary_lines": summary_lines,
        "truncated": truncated,
        "text": rendered,
    }
