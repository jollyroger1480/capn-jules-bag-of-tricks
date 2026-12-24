"""From an error to the code that raised it (`bag err [file | -]`).

Reads a traceback or compiler output, prints the error lines, and shows the source
around the lines it names. That replaces the usual follow-up of opening each file.

Understands Python, pytest, Node, Go, Rust (rustc and panics), TypeScript, linkers, and `path:line[:col]` as
printed by gcc, clang, mypy, eslint, and others.

The input is not trusted: only regular files inside the project are opened, never
secret files, and a link that leads out of the project counts as outside.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from .languages import EXT_LANG
from .log_compact import ERROR_LINE_RE, _clean_raw_lines, _traceback_ends
from .safety import git_root, inside, redact, strip_control
from .slicer import secret_error, slice_lines

PY_RE = re.compile(r'\s*File "([^"]+)", line (\d+)')
PANIC_RE = re.compile(r".{0,300}?\bpanicked at (?:.{0,300}, )?([^\s:'\",]+):(\d+):\d+:?\s*$")
OTHER_RES = (
    PANIC_RE,
    re.compile(r"\s*--> ([^:]+):(\d+):\d+\s*$"),  # rustc
    re.compile(r"([^\s(]+)\((\d+),\d+\): "),  # tsc
    re.compile(r"\s*at (?:[^()]{1,200} \()?(?:file://)?(/?[^\s():]+):(\d+):\d+\)?\s*$"),  # node
    re.compile(r"(?:\S*\bld(?:\.\w+)?: )?\s*([^\s:()'\"]+\.\w+):(\d+)(?=[:\s]|$)"),  # gcc, ld, mypy, pytest, go
)
RUSTC_ERROR_RE = re.compile(r"error(?:\[E\d+\])?: ")
RUSTC_DETAIL_RE = re.compile(r"\s*\d*\s*\|.*?\^+ (\S.*)|\s*= note: (expected .*)|\s+(found .*)")  # `^^^ expected X, found Y`
RUST_FAILED_RE = re.compile(r"test (\S+)(?: - should panic)? \.\.\. FAILED$")
RUST_THREAD_RE = re.compile(r"\s*thread '([^']+)'")
RUST_ECHO_RE = re.compile(r"For more information about (?:this error|an error), try")  # says less than the error above it
MAX_DETAILS = 6
LIBRARY_DIRS = {"site-packages", "dist-packages", "node_modules", ".venv", "venv", ".cargo", ".rustup"}
MAX_INPUT = 20_000_000
MAX_SOURCE = 5_000_000
MAX_MESSAGES = 6
LINE_CHARS = 300


def _locations(lines: list[str]) -> list[tuple[str, int]]:
    """(path, line) pairs, the most likely culprit first, each once."""
    python: list[tuple[str, int]] = []
    named: list[tuple[str, int]] = []  # on a line that states the error itself
    rest: list[tuple[str, int]] = []
    for text in lines:
        text = text[:2000]
        m = PY_RE.match(text)
        if m:
            python.append((m[1], int(m[2][:9])))
            continue
        for rx in OTHER_RES:
            m = rx.match(text)
            if m:
                (named if rx is PANIC_RE or ERROR_LINE_RE.search(text[m.end():]) else rest).append((m[1], int(m[2][:9])))
                break
    # Python prints the failing call last; everything else prints it first.
    return list(dict.fromkeys([*reversed(python), *named, *rest]))


def _details(lines: list[str], at: int) -> list[str]:
    """What the error on line `at` goes on to say: a panic's message and values, rustc's types, lld's references."""
    text = lines[at][:2000]
    out: list[str] = []
    if PANIC_RE.match(text):
        for ln in lines[at + 1:at + 1 + MAX_DETAILS]:
            if ln.startswith(("note: ", "stack backtrace:", "thread '", "---- ", "failures:", "test ")):
                break
            out.append(ln.strip())
    elif RUSTC_ERROR_RE.match(text):
        for ln in lines[at + 1:at + 60]:
            if ln.startswith(("error", "warning")):
                break
            m = RUSTC_DETAIL_RE.match(ln[:2000])
            if m:
                out.append(m[1] or m[2] or m[3])
    elif "undefined symbol" in text:
        for ln in lines[at + 1:at + 1 + MAX_DETAILS]:
            if not ln.startswith(">>> "):
                break
            out.append(ln)
    return [f"  {redact(ln)[:LINE_CHARS]}" for ln in out[:MAX_DETAILS]]


def _messages(lines: list[str]) -> list[str]:
    """The lines that say what went wrong: the first ones and the last ones."""
    picked = set(_traceback_ends(lines).values())
    for i, text in enumerate(lines):
        if PY_RE.match(text) or "Traceback (most recent call last)" in text:
            continue
        if text.startswith("E  ") or ERROR_LINE_RE.search(text[:2000]):
            picked.add(i)
    if any(PANIC_RE.match(lines[i][:2000]) or RUSTC_ERROR_RE.match(lines[i]) for i in picked):
        details = {i: _details(lines, i) for i in picked}
        told = {ln.strip() for group in details.values() for ln in group}
        # `test x ... FAILED` says less than the panic of x, but is all there is on a test that returned Err or did not panic.
        panicked = {m[1] for i in picked if PANIC_RE.match(lines[i][:2000]) and (m := RUST_THREAD_RE.match(lines[i]))}
        picked = {
            i for i in picked
            if not RUST_ECHO_RE.match(lines[i]) and redact(lines[i].strip())[:LINE_CHARS] not in told
            and not ((m := RUST_FAILED_RE.match(lines[i])) and m[1] in panicked)
        }
    order = sorted(picked)
    if len(order) > MAX_MESSAGES:
        half = MAX_MESSAGES // 2
        order = order[:half] + order[-half:]
    out: dict[tuple[str, ...], None] = {}
    for i in order:
        out[(redact(lines[i].strip())[:LINE_CHARS], *_details(lines, i))] = None
    return [ln for group in out for ln in group]


def _open_error(path: Path, root: Path) -> str | None:
    """Why a named file is not shown, or None when it may be."""
    try:
        if not inside(path, root):
            return "outside the project"
        if LIBRARY_DIRS & set(path.resolve().parts):
            return "library"
        if not path.is_file():
            return "no such file"
        if secret_error(path):
            return "secret file"
        if path.stat().st_size > MAX_SOURCE:
            return "too large"
    except (OSError, ValueError, RuntimeError):
        return "not readable"
    return None


def slice_errors(raw: str, *, cwd: Path | None = None, context: int = 4, frames: int = 3) -> dict[str, Any]:
    """Error lines plus the source around the first `frames` places inside the project."""
    here = (cwd or Path.cwd()).resolve()
    root = git_root(here) or here
    lines = _clean_raw_lines(raw[-MAX_INPUT:])
    messages = _messages(lines)
    shown: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    sizes: dict[str, int] = {}
    for name, number in _locations(lines):
        label = redact(strip_control(name))
        path = here / name
        why = _open_error(path, root)
        if why == "no such file" and _open_error(root / name, root) is None:  # cargo names files from the workspace root
            path, why = root / name, None
        if why is None and any(s["path"] == path and abs(s["line"] - number) <= context for s in shown):
            continue  # already in view
        if why is None and len(shown) >= max(1, frames):
            why = "more"
        if why:
            skipped.append({"file": label, "line": number, "why": why})
            continue
        try:
            res = slice_lines(path, max(1, number - context), number + context)
        except OSError:
            skipped.append({"file": label, "line": number, "why": "not readable"})
            continue
        body = res["text"].splitlines()[1:]
        mark = f"{number:4d} |"
        if EXT_LANG.get(path.suffix.lower()) not in (None, "python"):  # name what holds this line, not a neighbour
            res = {**res, "enclosing": slice_lines(path, number, number)["enclosing"]}
        stale = not any(ln.startswith(mark) for ln in body)
        shown.append({
            "path": path, "file": label, "line": number, "in": res["enclosing"][:1],
            "stale": stale,
            "code": [] if stale else [(">" if ln.startswith(mark) else " ") + ln for ln in body],
        })
        sizes[str(path)] = res["full_tokens"]

    out = list(messages)
    for s in shown:
        where = f" in {s['in'][0]}" if s["in"] else ""
        note = " (the file has no such line now)" if s["stale"] else ""
        out += [f"# {s['file']}:{s['line']}{where}{note}", *s["code"]]
    if skipped:
        listed = ", ".join(f"{s['file']}:{s['line']} ({s['why']})" for s in skipped[:6])
        out.append(f"# not shown: {listed}" + (f", +{len(skipped) - 6} more" if len(skipped) > 6 else ""))
    return {
        "root": str(root),
        "messages": messages,
        "frames": [{k: v for k, v in s.items() if k != "path"} for s in shown],
        "skipped": skipped,
        "raw_tokens": len(raw) // 4 + sum(sizes.values()),
        "text": "".join(f"{ln}\n" for ln in out),
    }


def cli_args(p: Any) -> None:
    p.add_argument("file", nargs="?", default="-", help="File with the error output, or '-' for stdin (default: stdin)")
    p.add_argument("-c", "--context", type=int, default=4, help="Source lines on each side (default: 4)")
    p.add_argument("-n", "--frames", type=int, default=3, help="Max places shown (default: 3)")
    p.add_argument("--json", action="store_true")


def cli_run(args: Any) -> int:
    from .cli import _read_input

    raw = _read_input(args.file, "Error")
    if raw is None:
        return 2
    res = slice_errors(raw, context=max(0, args.context), frames=args.frames)
    args.plain_tokens = res["raw_tokens"]
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "text"}, indent=2))
    else:
        print(res["text"], end="")
    if not res["messages"] and not res["frames"]:
        print("bag err: no error found in the input", file=sys.stderr)
        return 1
    return 0
