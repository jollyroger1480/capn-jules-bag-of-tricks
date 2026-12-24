"""Smart error & build-log compactor (`bag log`).

Turns bloated 30-100 KB build/render logs into tight ~150-token diagnostic windows:
  - Strips ANSI color/cursor escape codes
  - Collapses carriage-return (`\r`) progress bar redraws into their final state
  - Drops noisy progress-bar tick spam (sd-cli/tqdm/ffmpeg/pip bars)
  - Deduplicates repeated adjacent/frequent lines with `(xN)` counters
  - Extracts `±context` lines around real errors/tracebacks/failures (or compact head+tail if clean)
"""
from __future__ import annotations

import re
from typing import Any

from .safety import redact, strip_control

# CSI | OSC ended by BEL or ESC \ | charset and other two/three-byte escapes. The OSC body stops
# at any ESC, so many unterminated "ESC ]" starts cannot each rescan the rest of the line.
ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\](?:[^\x07\x1b]*(?:\x07|\x1b\\))?|\x1b[ -/]+[0-~]|\x1b[0-Z\\^-~]"
)
PROGRESS_SPAM_RE = re.compile(
    r"^\s*(?:\|[#=>\-\s]{8,}\|.*|frame=\s*\d+\s+fps=.*|\d+%\|[█▉▊▋▌▍▎▏\s]+\|.*|Downloading\s+\d+%.*)$"
)
# `(?:Error|Exception)\b` without a leading \b or \w* finds any FooError in linear time.
ERROR_LINE_RE = re.compile(
    r"(?:Error|Exception)\b|--- FAIL|"
    r"(?i:\b(?:fail:|panic:)|"
    r"\b(?:traceback|error|exception|fatal|failed|segfault|segmentation fault|"
    r"undefined reference to|undefined symbol|multiple definition of|panicked at|"
    r"oom|out of memory|killed|exit(?:ed)? with code [1-9])\b)"
)
TRACEBACK = "Traceback (most recent call last)"


def _clean_raw_lines(raw: str) -> list[str]:
    out: list[str] = []
    for raw_ln in raw.split("\n"):
        raw_ln = raw_ln.rstrip("\r")
        if "\r" in raw_ln:
            parts = [ANSI_RE.sub("", p) for p in raw_ln.split("\r")]
            parts = [p for p in parts if p.strip()]
            cleaned = parts[-1].rstrip() if parts else ""
        else:
            cleaned = ANSI_RE.sub("", raw_ln).rstrip()
        cleaned = strip_control(cleaned)
        if not cleaned:
            continue
        if PROGRESS_SPAM_RE.match(cleaned):
            continue
        out.append(cleaned)
    return out


def _counted(line: str, count: int) -> str:
    # Redact here: the "(xN)" suffix would hide `TOKEN=...` from end-of-line patterns.
    return f"{redact(line)}  (x{count})" if count > 1 else line


def _dedupe_adjacent(lines: list[str]) -> list[str]:
    out: list[str] = []
    prev = None
    count = 0
    for ln in lines:
        if ln == prev:
            count += 1
        else:
            if prev is not None:
                out.append(_counted(prev, count))
            prev = ln
            count = 1
    if prev is not None:
        out.append(_counted(prev, count))
    return out


def _traceback_ends(lines: list[str]) -> dict[int, int]:
    """Map each `Traceback` line to its final exception line (the first line not indented under it)."""
    ends: dict[int, int] = {}
    covered = -1
    for i, ln in enumerate(lines):
        col = ln.find(TRACEBACK)
        if col < 0 or i <= covered:
            continue
        j = i + 1
        while j < len(lines) and lines[j][col:col + 1].isspace():  # `col` skips a log prefix
            j += 1
        covered = ends[i] = min(j, len(lines) - 1)
    return ends


def _render(lines: list[str], picked: list[int]) -> list[str]:
    out: list[str] = []
    prev = None
    for idx in sorted(picked):
        if prev is not None and idx > prev + 1:
            out.append(f"... ({idx - prev - 1} lines omitted) ...")
        out.append(lines[idx])
        prev = idx
    return out


def _fit_errors(lines: list[str], picked: list[int], errors: list[int], headers: set[int], max_lines: int) -> list[str]:
    """At most `max_lines` output lines: error lines first, then the context nearest to one."""
    main = [i for i in errors if i not in headers]
    # First errors (the cause) and last errors (the outcome) outrank the ones between.
    ranked = [i for pair in zip(main, reversed(main)) for i in pair]
    ranked += sorted(headers)
    dist = dict.fromkeys(errors, 0)
    order = sorted(picked)
    for seq in (order, order[::-1]):
        last = None
        for i in seq:
            if dist.get(i) == 0:
                last = i
            elif last is not None:
                dist[i] = min(dist.get(i, len(lines)), abs(i - last))
    ranked += sorted(picked, key=lambda i: (dist.get(i, len(lines)), i))
    ranked = list(dict.fromkeys(ranked))

    # Adding a line never shortens the rendering, so the largest fit can be bisected.
    lo, hi = 0, min(len(ranked), max_lines)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(_render(lines, ranked[:mid])) <= max_lines:
            lo = mid
        else:
            hi = mid - 1
    if lo >= len(errors):
        return _render(lines, ranked[:lo])
    # Gap markers would push out error lines: one closing note instead.
    keep = max_lines if max_lines < 2 else max_lines - 1
    out = [lines[i] for i in sorted(ranked[:keep])]
    if max_lines >= 2:
        out.append(f"... ({len(picked) - len(out)} lines truncated, gaps not marked) ...")
    return out


def compact_log(
    raw: str,
    *,
    context: int = 12,
    max_lines: int = 80,
) -> dict[str, Any]:
    raw_tokens = max(1, (len(raw) + 3) // 4)
    context = max(0, context)
    max_lines = max(0, max_lines)
    cleaned = _dedupe_adjacent(_clean_raw_lines(raw))

    tb_ends = _traceback_ends(cleaned)
    errors = {i for i, ln in enumerate(cleaned) if ERROR_LINE_RE.search(ln)}
    errors.update(tb_ends.values())  # KeyboardInterrupt and friends have no "Error" in the name
    err_indices = sorted(errors)
    if err_indices:
        # ±context around every error; a traceback window runs on to its exception line
        picked: list[int] = []
        nxt = 0
        for idx in err_indices:
            end = min(len(cleaned), tb_ends.get(idx, idx) + context + 1)
            start = max(nxt, idx - context)
            if start < end:
                picked.extend(range(start, end))
                nxt = end
        selected = _render(cleaned, picked)
        if len(selected) > max_lines:
            selected = _fit_errors(cleaned, picked, err_indices, set(tb_ends) - set(tb_ends.values()), max_lines)
        mode = "error-window"
    else:
        # Clean log: keep short head + tail
        if len(cleaned) <= max_lines:
            selected = cleaned
        elif max_lines <= 1:
            selected = cleaned[-1:] if max_lines else []
        else:
            head = (max_lines - 1) // 2
            tail = max_lines - 1 - head
            selected = cleaned[:head] + [f"... ({len(cleaned) - head - tail} lines omitted) ..."] + cleaned[-tail:]
        mode = "head-tail"

    text = redact("\n".join(selected)) + ("\n" if selected else "")
    out_tokens = max(1, (len(text) + 3) // 4)
    saved_pct = round(max(0.0, (1.0 - out_tokens / raw_tokens) * 100.0), 1)
    return {
        "mode": mode,
        "error_hits": len(err_indices),
        "raw_lines": len(raw.splitlines()),
        "kept_lines": len(selected),
        "raw_tokens": raw_tokens,
        "compact_tokens": out_tokens,
        "saved_pct": saved_pct,
        "text": text,
    }
