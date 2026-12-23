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

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
PROGRESS_SPAM_RE = re.compile(
    r"^\s*(?:\|[#=>\-\s]{8,}\|.*|frame=\s*\d+\s+fps=.*|\d+%\|[█▉▊▋▌▍▎▏\s]+\|.*|Downloading\s+\d+%.*)$"
)
ERROR_LINE_RE = re.compile(
    r"(?i)\b(?:traceback|error|exception|fatal|failed|fail:|panic:|segfault|segmentation fault|"
    r"assertionerror|modulenotfounderror|importerror|syntaxerror|typeerror|valueerror|"
    r"keyerror|runtimeerror|oom|out of memory|killed|exit(?:ed)? with code [1-9])\b"
)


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
        if not cleaned:
            continue
        if PROGRESS_SPAM_RE.match(cleaned):
            continue
        out.append(cleaned)
    return out


def _dedupe_adjacent(lines: list[str]) -> list[str]:
    out: list[str] = []
    prev = None
    count = 0
    for ln in lines:
        if ln == prev:
            count += 1
        else:
            if prev is not None:
                out.append(f"{prev}  (x{count})" if count > 1 else prev)
            prev = ln
            count = 1
    if prev is not None:
        out.append(f"{prev}  (x{count})" if count > 1 else prev)
    return out


def compact_log(
    raw: str,
    *,
    context: int = 12,
    max_lines: int = 80,
) -> dict[str, Any]:
    raw_tokens = max(1, (len(raw) + 3) // 4)
    cleaned = _dedupe_adjacent(_clean_raw_lines(raw))

    err_indices = [i for i, ln in enumerate(cleaned) if ERROR_LINE_RE.search(ln)]
    if err_indices:
        # Merge overlapping ±context windows around error hits
        windows: list[tuple[int, int]] = []
        for idx in err_indices:
            st = max(0, idx - context)
            en = min(len(cleaned), idx + context + 1)
            if windows and st <= windows[-1][1] + 1:
                windows[-1] = (windows[-1][0], max(windows[-1][1], en))
            else:
                windows.append((st, en))
        selected: list[str] = []
        for wi, (st, en) in enumerate(windows):
            if wi > 0:
                selected.append(f"... ({st - windows[wi - 1][1]} lines omitted) ...")
            selected.extend(cleaned[st:en])
        mode = "error-window"
    else:
        # Clean log: keep short head + tail
        if len(cleaned) <= max_lines:
            selected = cleaned
        else:
            half = max(5, max_lines // 2)
            selected = cleaned[:half] + [f"... ({len(cleaned) - 2 * half} lines omitted) ..."] + cleaned[-half:]
        mode = "head-tail"

    if len(selected) > max_lines:
        keep_head = max_lines // 3
        keep_tail = max_lines - keep_head - 1
        selected = selected[:keep_head] + [f"... ({len(selected) - max_lines + 1} lines truncated) ..."] + selected[-keep_tail:]

    text = "\n".join(selected) + ("\n" if selected else "")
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
