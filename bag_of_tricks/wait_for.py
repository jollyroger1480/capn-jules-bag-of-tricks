"""Wait for a process, a systemd unit, or a line in a log (`bag wait`), always with a time limit.

`pgrep -f NAME` in a loop finds the shell that runs the loop and never ends. `bag wait cmd`
leaves out itself and every process above it, and waits only for the processes it found at
the start. A process id is held with a pidfd, so a reused number is not mistaken for the job.
"""
from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .safety import redact, strip_control

EX_TIMEOUT = 124  # as timeout(1)
PROC = Path("/proc")
LINE_MAX = 1 << 16


def _start_time(pid: int) -> str | None:
    """When the process started, in clock ticks; None once it is gone or a zombie."""
    try:
        fields = (PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
    except OSError:
        return None
    return None if len(fields) < 20 or fields[0] in "ZX" else fields[19]


def _command(pid: int) -> str:
    try:
        raw = (PROC / str(pid) / "cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def _ancestors() -> set[int]:
    out, pid = set(), os.getpid()
    while pid > 0 and pid not in out:
        out.add(pid)
        try:
            pid = int((PROC / str(pid) / "stat").read_text(errors="replace").rpartition(")")[2].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return out


def matching(pattern: str) -> list[int]:
    """Processes whose command line matches, without this one and its parents."""
    rx = re.compile(pattern)
    own = _ancestors()
    pids = sorted(int(d.name) for d in PROC.iterdir() if d.name.isdigit() and int(d.name) not in own)
    return [pid for pid in pids if rx.search(_command(pid)) and _start_time(pid)]


def wait_pids(pids: list[int], deadline: float, every: float) -> list[int]:
    """Wait until every process has ended. Returns the ones still running at the deadline."""
    left = []
    for pid, born in [(pid, _start_time(pid)) for pid in pids]:
        if born is None:
            continue
        try:
            fd = os.pidfd_open(pid)
        except (AttributeError, OSError):  # Python 3.8, an old kernel, or gone just now
            while _start_time(pid) == born and time.monotonic() < deadline:
                time.sleep(max(0.0, min(every, deadline - time.monotonic())))
        else:
            try:
                poll = select.poll()
                poll.register(fd, select.POLLIN)
                if _start_time(pid) == born:
                    poll.poll(max(0, int((deadline - time.monotonic()) * 1000)))
            finally:
                os.close(fd)
        if _start_time(pid) == born:
            left.append(pid)
    return left


def _unit_state(unit: str, scope: str) -> dict[str, str]:
    r = subprocess.run(
        ["systemctl", f"--{scope}", "show", "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus", "--", unit],
        capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=15,
    )
    return dict(ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln)


def wait_unit(unit: str, deadline: float, every: float, *, scope: str | None = None, until_active: bool = False) -> tuple[int, str]:
    """Wait until a unit has finished, or with `until_active` until it runs.

    systemd unloads a finished `systemd-run` unit; one that failed stays, unless it was started
    with --collect. So a unit that is gone after it was seen counts as finished.
    """
    for used in [scope] if scope else ["user", "system"]:
        info = _unit_state(unit, used)
        if info.get("LoadState") not in (None, "not-found"):
            break
    else:
        return 2, f"no unit named {unit}"
    while True:
        state = info.get("ActiveState", "")
        failed = state == "failed" or info.get("Result") not in (None, "", "success")
        if info.get("LoadState") == "not-found":
            return (1 if until_active else 0), f"{unit} ended and was unloaded (its result is only in the journal)"
        said = f"{unit} [{used}] {state} ({info.get('SubState')}), result {info.get('Result')}, exit status {info.get('ExecMainStatus')}"
        if state == "failed" or (state == "active" and until_active):
            return int(state == "failed"), said
        if state == "inactive" and not until_active:
            return int(failed), said
        if time.monotonic() >= deadline:
            return EX_TIMEOUT, said
        time.sleep(max(0.0, min(every, deadline - time.monotonic())))
        info = _unit_state(unit, used)


def wait_log(path: Path, pattern: str, deadline: float, every: float, *, from_start: bool = False) -> str | None:
    """The first line that matches, or None at the deadline.

    Only lines written from now on count, unless `from_start`. The file may appear later, be
    cut, or be replaced (log rotation).
    """
    rx = re.compile(pattern)
    seen: tuple[int, int] | None = None
    pos, rest = 0, b""
    first = True
    while True:
        try:
            with path.open("rb") as fh:
                st = os.fstat(fh.fileno())
                if seen != (st.st_dev, st.st_ino) or st.st_size < pos:
                    pos, rest = (st.st_size if first and not from_start else 0), b""
                    seen = (st.st_dev, st.st_ino)
                fh.seek(pos)
                while chunk := fh.read(1 << 20):
                    pos += len(chunk)
                    *lines, rest = (rest + chunk).split(b"\n")
                    rest = rest[-LINE_MAX:]
                    for raw in [*lines, rest]:  # the last line may still lack its newline
                        text = raw.decode("utf-8", "replace")
                        if rx.search(text):
                            return text.strip()
        except FileNotFoundError:
            pass
        first = False
        if time.monotonic() >= deadline:
            return None
        time.sleep(max(0.0, min(every, deadline - time.monotonic())))


def cli_args(p: Any) -> None:
    p.description += (
        ". Exit code: 0 done, 1 the unit failed or no process matched, 2 bad request, 124 time is up."
    )
    p.add_argument("what", choices=["pid", "cmd", "unit", "log"],
                   help="pid N..: processes end; cmd REGEX: the processes running now that match end; "
                        "unit NAME: it finishes; log FILE REGEX: a new line matches")
    p.add_argument("target", nargs="+", metavar="target")
    p.add_argument("-t", "--timeout", type=float, default=600, help="Seconds until giving up (default: 600)")
    p.add_argument("--every", type=float, default=1.0, help="Seconds between looks at a unit or log (default: 1)")
    p.add_argument("--from-start", action="store_true", help="log: lines already in the file count too")
    p.add_argument("--active", action="store_true", help="unit: wait until it runs instead of until it finishes")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--user", dest="scope", action="store_const", const="user", help="unit: only the user manager")
    where.add_argument("--system", dest="scope", action="store_const", const="system", help="unit: only the system manager")
    p.add_argument("--json", action="store_true")


def _wait(args: Any, deadline: float) -> tuple[int, str]:
    every = max(0.05, args.every)
    count = {"pid": len(args.target), "log": 2}.get(args.what, 1)
    if len(args.target) != count:
        raise ValueError(f"`bag wait {args.what}` takes {count} value(s), got {len(args.target)}; quote a pattern with spaces")
    if args.what == "unit":
        return wait_unit(args.target[0], deadline, every, scope=args.scope, until_active=args.active)
    if args.what == "log":
        line = wait_log(Path(args.target[0]).expanduser(), args.target[1], deadline, every, from_start=args.from_start)
        return (EX_TIMEOUT, f"no matching line in {args.target[0]}") if line is None else (0, line[:500])
    if args.what == "pid":
        if not all(t.isdigit() and int(t) for t in args.target):
            raise ValueError("a process id is a number above 0")
        pids = [int(t) for t in args.target]
    else:
        pids = matching(args.target[0])
        if not pids:
            return 1, "no process matches"
        for pid in pids:
            print(f"waiting for {pid}: {strip_control(redact(_command(pid)))[:160]}", file=sys.stderr)
    left = wait_pids(pids, deadline, every)
    if left:
        return EX_TIMEOUT, f"still running: {' '.join(map(str, left))}"
    return 0, f"ended: {' '.join(map(str, pids))}"


def cli_run(args: Any) -> int:
    began = time.monotonic()
    try:
        code, said = _wait(args, began + max(0.0, args.timeout))
    except (OSError, ValueError, re.error, subprocess.SubprocessError) as exc:
        print(f"bag wait: {exc}", file=sys.stderr)
        return 2
    said = strip_control(redact(said))
    took = round(time.monotonic() - began, 1)
    if args.json:
        print(json.dumps({"exit": code, "seconds": took, "result": said}))
    else:
        print(f"{'TIME IS UP' if code == EX_TIMEOUT else 'done' if code == 0 else 'FAILED'} after {took:g}s: {said}")
    return code
