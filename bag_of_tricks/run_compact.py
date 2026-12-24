"""Compact command runner (`bag run -- <cmd...>`).

Runs a command with stdout+stderr merged, keeps the whole output in a private
log file, and prints only what matters: a one-line exit summary, test/build
summary lines, error windows and the last few lines, capped with an explicit
note. A timeout kills the whole process group.

The log is redacted before it is kept, because the next step is usually to open
it. Above MAX_REDACT_BYTES that would take too long: the log then stays as the
command wrote it (mode 0600) and the header says so.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, BinaryIO

from . import config
from .log_compact import ERROR_LINE_RE, _clean_raw_lines, _dedupe_adjacent, _traceback_ends
from .safety import file_tokens, git_root, private_dir, redact, strip_control, write_private

# A line made only of rule/dot characters, with or without a percentage: "....  [ 50%]".
NOISE_RE = re.compile(r"[\s.\-_=*#>|/\\+~]{3,}(?:\[?\s*\d{1,3}%\]?)?\s*")
# A pytest progress row with nothing but passes and skips.
PYTEST_ROW_RE = re.compile(r"\S+\.py [.sx]+\s*(?:\[\s*\d{1,3}%\])?")
SUMMARY_RE = re.compile(
    r"(?i)(?:\b\d+ (?:passed|failed|errors?|skipped|deselected|xfailed|xpassed)\b"
    r"|test result:"
    r"|\b\d+ (?:passing|failing|pending)\b"
    r"|^(?:ok|FAIL)\s+\S+"
    r"|\bno tests ran\b)"
)
RUNS_TESTS = {"test", "check", "regtest", "pytest", "ctest"}
MAX_LOGS = 30
MAX_SUMMARIES = 8
MAX_ERRORS = 20
MIN_LINES = 40
LINE_CHARS = 300
CONTEXT = 2
TIMEOUT_EXIT = 124
KILL_GRACE = 1.0
MAX_REDACT_BYTES = 8_000_000
HEAD_BYTES = 500_000
TAIL_BYTES = 3_000_000
UNREAD_MARK = "[bag:"


def _prune_logs(log_dir: Path, keep: int = MAX_LOGS) -> None:
    """Drop all but the newest logs; only files this module made."""
    aged: list[tuple[float, Path]] = []
    for p in log_dir.glob("run-*.log"):
        try:
            aged.append((p.lstat().st_mtime, p))
        except OSError:
            continue
    aged.sort(key=lambda item: item[0], reverse=True)
    for _, stale in aged[keep:]:
        try:
            stale.unlink()
        except OSError:
            pass


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """TERM first so a test runner can flush, then KILL whatever is left of the group."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            pass
        try:
            proc.wait(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            pass


def _count_lines(fh: BinaryIO) -> int:
    fh.seek(0)
    count, last = 0, b"\n"
    while chunk := fh.read(1 << 20):
        count += chunk.count(b"\n")
        last = chunk[-1:]
    return count + (last != b"\n")


def _finish_log(fh: BinaryIO, log_path: Path) -> tuple[str, int, bool]:
    """(redacted text to summarise, line count, was the log itself redacted)."""
    size = fh.seek(0, os.SEEK_END)
    count = _count_lines(fh)
    fh.seek(0)
    if size <= MAX_REDACT_BYTES:
        text = redact(fh.read(MAX_REDACT_BYTES).decode("utf-8", errors="replace"))
        write_private(log_path, text)
        return text, count, True
    head = fh.read(HEAD_BYTES)
    fh.seek(size - TAIL_BYTES)
    tail = fh.read(TAIL_BYTES)
    skipped = size - HEAD_BYTES - TAIL_BYTES
    unread = max(0, count - head.count(b"\n") - tail.count(b"\n"))
    text = "\n".join((
        head.decode("utf-8", errors="replace"),
        f"{UNREAD_MARK} {unread} lines ({skipped / 1e6:.1f} MB) in the middle not examined]",
        tail.decode("utf-8", errors="replace"),
    ))
    return redact(text), count, False


def _clean_lines(text: str) -> list[str]:
    kept = [
        ln for ln in _clean_raw_lines(text)
        if not NOISE_RE.fullmatch(ln) and not PYTEST_ROW_RE.fullmatch(ln)
    ]
    out: list[str] = []
    for ln in _dedupe_adjacent(kept):
        ln = redact(ln)  # escape codes inside a token hid it from the first pass
        out.append(ln if len(ln) <= LINE_CHARS else f"{ln[:LINE_CHARS]}… (+{len(ln) - LINE_CHARS} chars)")
    return out


def _rank(lines: list[str], failed: bool, tail: int) -> list[int]:
    """Line indexes worth showing, most important first."""
    n = len(lines)
    everything = range(n)
    last = list(everything)[max(0, n - tail):] if tail > 0 else []
    summaries = [i for i in everything if SUMMARY_RE.search(lines[i])][-MAX_SUMMARIES:]
    ends = _traceback_ends(lines)
    found = sorted({i for i in everything if ERROR_LINE_RE.search(lines[i])} | set(ends.values()))
    main = [i for i in found if i not in ends]
    # The first error is usually the cause and the last one the outcome.
    errors = list(dict.fromkeys(i for pair in zip(main, reversed(main)) for i in pair))[:MAX_ERRORS]
    near: list[int] = []
    for i in errors:
        near.extend(j for d in range(1, CONTEXT + 1) for j in (i - d, i + d) if 0 <= j < n)
    for start, end in ends.items():
        if end in errors:
            near.extend(range(end, start - 1, -1))

    order = summaries + last[-3:]
    order += errors + last[::-1] + near if failed else last[::-1] + errors + near
    limit = max(MIN_LINES, 2 * tail)
    if n <= limit:
        order += everything
    elif not errors:
        order += range(5)
    return list(dict.fromkeys(order))[:limit]


def _gap(count: int) -> str:
    return f"... ({count} line{'' if count == 1 else 's'} omitted) ..."


def _render(lines: list[str], picked: set[int]) -> list[str]:
    out: list[str] = []
    prev = -1
    for idx in [*sorted(picked), len(lines)]:
        if idx > prev + 1:
            out.append(_gap(idx - prev - 1))
        if idx < len(lines):
            out.append(lines[idx])
        prev = idx
    return out


def _fit(lines: list[str], ranked: list[int], budget: int | None) -> set[int]:
    """The leading part of `ranked` whose rendering, gap markers included, fits `budget` chars."""
    if budget is None:
        return set(ranked)
    marker = len(_gap(len(lines))) + 2
    used = marker
    picked: set[int] = set()
    for idx in ranked:
        cost = len(lines[idx]) + 1
        if idx - 1 not in picked and idx + 1 not in picked:
            cost += marker  # a separate block adds at most one more gap
        if used + cost > budget:
            continue
        picked.add(idx)
        used += cost
    return picked


def run_compact(
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    timeout: float | None = None,
    tail: int = 15,
    max_chars: int = 3000,
    log_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Run `cmd`, keep its output in a private log, and return a compact exit summary."""
    argv = [str(part) for part in cmd]
    if not argv:
        raise ValueError("empty command")
    if timeout is not None and not timeout > 0:
        raise ValueError("timeout must be more than 0 seconds")
    out_dir = private_dir(Path(log_dir) if log_dir is not None else config.get_cache_dir() / "runs")

    fd, name = tempfile.mkstemp(prefix=time.strftime("run-%m%d-%H%M%S-"), suffix=".log", dir=out_dir)  # 0600
    log_path = Path(name)
    timed_out = False
    # The command writes straight to the file: with a pipe, a background child that
    # keeps it open would hold us here long after the command itself has ended.
    with os.fdopen(fd, "w+b") as log:
        start = time.monotonic()
        try:
            proc = subprocess.Popen(  # noqa: S603 - argument list, never a shell string
                argv,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(cwd) if cwd is not None else None,
                start_new_session=True,
            )
        except (OSError, ValueError):
            log_path.unlink(missing_ok=True)
            raise
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
        except BaseException:  # Ctrl-C or SIGTERM: the group is in its own session, so end it here
            _kill_group(proc)
            raise
        elapsed = time.monotonic() - start
        text, line_count, log_redacted = _finish_log(log, log_path)
    _prune_logs(out_dir)

    code = proc.returncode or 0
    sig_note = ""
    if code < 0 and not timed_out:
        try:
            sig_note = f" ({signal.Signals(-code).name})"
        except ValueError:
            sig_note = f" (signal {-code})"
        code = 128 - code
    exit_code: Any = "timeout" if timed_out else code

    header = (
        f"# exit {exit_code}{sig_note} in {elapsed:.2f}s, {line_count} lines -> {log_path}"
        + ("" if log_redacted else " (large: log NOT redacted)") + "\n"
    )
    lines = _clean_lines(text)
    ranked = _rank(lines, timed_out or code != 0, max(0, tail))
    if not log_redacted:  # always say that part of the output was never looked at
        ranked = list(dict.fromkeys([i for i, ln in enumerate(lines) if ln.startswith(UNREAD_MARK)][:1] + ranked))
    note_room = 60
    budget = max(0, max_chars - len(header) - note_room) if max_chars and max_chars > 0 else None
    picked = _fit(lines, ranked, budget)
    cut = len(ranked) - len(picked)
    body = _render(lines, picked)
    if cut:
        note = f"... ({cut} lines cut, full log: see above)"
        body = [*body, note] if picked else [note]
    output = "".join(f"{ln}\n" for ln in body)

    return {
        "cmd": [redact(part) for part in argv],
        "cwd": str(cwd) if cwd is not None else None,
        "exit": exit_code,
        "timed_out": timed_out,
        "seconds": round(elapsed, 3),
        "lines": line_count,
        "log_path": str(log_path),
        "log_redacted": log_redacted,
        "truncated_lines": cut,
        "output": output,
        "text": header + output,
    }


def cli_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("cmd", nargs=argparse.REMAINDER, help="Command to run (prefix with --)")
    p.add_argument("--test", action="store_true", help="Run this repo's own test command; more arguments go after --")
    p.add_argument("--timeout", type=float, default=None, help="Kill the process group after N seconds")
    p.add_argument("--tail", type=int, default=15, help="Trailing lines always kept (default: 15)")
    p.add_argument("--max-chars", type=int, default=3000, help="Max output chars (default: 3000)")
    p.add_argument("--json", action="store_true")


def _test_commands(extra: list[str]) -> tuple[list[list[str]], Path] | None:
    """The test command of the current folder, else of its git root, after the build it needs, and where to run them."""
    from .ctx_pack import detect_test_commands

    here = Path.cwd()
    root = git_root(here) or here
    for folder in dict.fromkeys((here, root)):
        build: list[list[str]] = []
        for line in detect_test_commands(folder):
            words = shlex.split(line)
            if words[:2] == ["cmake", "-B"] and not (folder / words[2] / "CMakeCache.txt").exists():  # not configured yet
                build = [words]
            if words[:2] == ["cmake", "--build"]:  # ctest runs what was built last; the other tools build by themselves
                build = [*build, words]
            if not RUNS_TESTS & {Path(words[0]).name, *words[1:]}:  # `cmake --build build` only builds
                continue
            if words[0] in ("npm", "cargo") and extra:
                words.append("--")
            return [*(build if words[0] == "ctest" else []), [*words, *extra]], folder
    return None


def _on_term(signum: int, _frame: Any) -> None:
    raise SystemExit(128 + signum)


def cli_run(args: argparse.Namespace) -> int:
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    cwd = None
    cmds = [cmd]
    if args.test:
        found = _test_commands(cmd)
        if found is None:
            print("bag run --test: no test command found here; use: bag run -- <cmd...>", file=sys.stderr)
            return 2
        cmds, cwd = found
    if not cmds[0]:
        print("bag run: no command given (usage: bag run -- <cmd...>)", file=sys.stderr)
        return 2
    old_term = None
    try:
        old_term = signal.signal(signal.SIGTERM, _on_term)  # so an outer timeout leaves no orphans
    except ValueError:  # not the main thread
        pass
    try:
        tokens, left = 0, args.timeout
        for cmd in cmds:  # a step that fails is the last one, and the one reported
            result = run_compact(cmd, cwd=cwd, timeout=left, tail=args.tail, max_chars=args.max_chars)
            tokens += file_tokens(result["log_path"])
            if result["exit"] != 0:
                break
            if left is not None:  # --timeout is for all steps together
                left = max(0.001, left - result["seconds"])
    except (OSError, ValueError) as exc:
        print(f"bag run: {strip_control(str(exc))}", file=sys.stderr)
        return 2
    finally:
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)
    args.plain_tokens = tokens
    if args.json:
        print(json.dumps({k: v for k, v in result.items() if k != "text"}, indent=2))
    else:
        if args.test:
            print(f"# test: {strip_control(shlex.join(result['cmd']))}")
        sys.stdout.write(result["text"])
    return TIMEOUT_EXIT if result["timed_out"] else int(result["exit"])
