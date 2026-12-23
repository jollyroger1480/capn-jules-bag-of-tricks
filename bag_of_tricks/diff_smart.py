"""AST-aware smart git diff (`bag diff`).

Runs `git diff` (or `--cached` for `--staged`), filters out binaries, lockfiles,
minified bundles, and generated source maps, maps Python hunk line ranges to
enclosing AST symbols via `slicer.list_symbols()`, and caps rendered output cleanly
to a token budget with an explicit truncation footer and savings ratio.
"""
from __future__ import annotations

from bisect import bisect_right
import heapq
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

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

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
DIFF_HEADER_RE = re.compile(r"^diff --git a/(.*?) b/(.*?)$")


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
        for ln in cur_lines:
            if ln.startswith("--- a/"):
                old_p = ln[6:].strip()
            elif ln.startswith("+++ b/"):
                new_p = ln[6:].strip()
            elif ln.startswith("Binary files ") or ln.startswith("Binary patch") or ln == "GIT binary patch":
                is_binary = True
        path = new_p or old_p or cur_path
        sections.append({"path": path, "lines": cur_lines, "binary": is_binary})
        cur_lines = []
        cur_path = ""

    for ln in raw_diff.splitlines():
        if ln.startswith("diff --git "):
            _flush()
            m = DIFF_HEADER_RE.match(ln)
            cur_path = m.group(2) if m else ""
            cur_lines = [ln]
        elif cur_lines:
            cur_lines.append(ln)
    _flush()
    return sections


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


def _analyze_section(repo: Path, sec: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    rel = sec["path"]
    lines = sec["lines"]
    is_py = rel.lower().endswith(".py")
    syms: list[dict[str, Any]] = []
    if is_py:
        fp = repo / rel
        if fp.is_file():
            syms = list_symbols(fp)
    sym_index = _build_symbol_index(syms) if syms else ([], [])

    per_sym: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    total_add = 0
    total_del = 0
    old_ln = 0
    new_ln = 0
    hunk_old_start = 0
    in_hunk = False

    for ln in lines:
        hm = HUNK_RE.match(ln)
        if hm:
            hunk_old_start = int(hm.group(1))
            old_ln = hunk_old_start
            new_ln = int(hm.group(3))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if ln.startswith("+"):
            total_add += 1
            sym = _enclosing_symbol(syms, new_ln, index=sym_index) if syms else None
            key = sym or ""
            per_sym[key][0] += 1
            new_ln += 1
        elif ln.startswith("-"):
            total_del += 1
            probe_ln = old_ln if old_ln > 0 else max(1, hunk_old_start)
            sym = _enclosing_symbol(syms, probe_ln, index=sym_index) if syms else None
            key = sym or ""
            per_sym[key][1] += 1
            old_ln += 1
        elif ln.startswith(" "):
            old_ln += 1
            new_ln += 1
        elif ln.startswith("\\"):
            continue

    entries: list[dict[str, Any]] = []
    if per_sym:
        for sym, (add, rem) in per_sym.items():
            entries.append({"file": rel, "symbol": sym or None, "added": add, "removed": rem})
    else:
        entries.append({"file": rel, "symbol": None, "added": total_add, "removed": total_del})
    return entries, total_add, total_del


def smart_diff(
    repo_dir: Path,
    *,
    base: str | None = None,
    staged: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    root = repo_dir.resolve()
    cmd = ["git", "-C", str(root), "diff", "--no-color", "--no-ext-diff"]
    if staged:
        cmd.append("--cached")
    if base:
        cmd.append(base)

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "repo": str(root),
            "base": base,
            "staged": staged,
            "error": str(exc),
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

    if proc.returncode != 0:
        err = proc.stderr.strip() or f"git diff exited {proc.returncode}"
        return {
            "repo": str(root),
            "base": base,
            "staged": staged,
            "error": err,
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

    raw_diff = proc.stdout
    return summarize_raw_diff(raw_diff, root, base=base, staged=staged, max_tokens=max_tokens)


def summarize_raw_diff(
    raw_diff: str,
    repo_dir: Path,
    *,
    base: str | None = None,
    staged: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> dict[str, Any]:
    """Filter, annotate with Python AST symbols, and cap an already-captured unified diff."""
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
        entries, _, _ = _analyze_section(root, sec)
        symbol_entries.extend(entries)
        for e in entries:
            if e["symbol"]:
                summary_lines.append(f"{e['file']}: {e['symbol']} (+{e['added']}/-{e['removed']})")
            else:
                summary_lines.append(f"{e['file']} (+{e['added']}/-{e['removed']})")
        kept_blocks.append("\n".join(sec["lines"]))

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
        sk_preview = ", ".join(f"{s['file']} ({s['reason']})" for s in skipped[:8])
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
        all_header_lines = header.splitlines()
        body_lines = body.splitlines() if body else []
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
        rendered = kept_txt + footer
    else:
        rendered = combined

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
