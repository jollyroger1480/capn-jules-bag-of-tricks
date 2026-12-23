"""State of a systemd unit plus its last relevant log lines (`bag svc [unit]`).

Read-only: it runs `systemctl show`, `systemctl list-units`, and `journalctl`, nothing
else. A user unit wins over a system unit of the same name. Without a unit it lists the
failed ones.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from typing import Any

from .log_compact import compact_log
from .safety import redact, strip_control

UNIT_RE = re.compile(r"[A-Za-z0-9:_.\\@][A-Za-z0-9:_.\\@-]{0,254}")
FIELDS = (
    "Id", "Description", "LoadState", "ActiveState", "SubState", "UnitFileState", "Result", "ExecMainStatus",
    "MainPID", "NRestarts", "MemoryCurrent", "ActiveEnterTimestamp", "InactiveEnterTimestamp",
    "NextElapseUSecRealtime", "LastTriggerUSec",
)
STAMP_RE = re.compile(r"(?m)^(\d{4}-\S+T[\d:]{8})[+-][\d:]{4,5} \S+ ")  # zone and host repeat on every line
TIMEOUT = 15


def _run(argv: list[str]) -> tuple[int, str, str]:
    env = {**os.environ, "LC_ALL": "C", "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0"}
    try:
        proc = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT, env=env)
    except FileNotFoundError:
        raise RuntimeError(f"{argv[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{argv[0]} did not answer in {TIMEOUT}s") from None
    return proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")


def _scopes(scope: str | None) -> list[str]:
    return [scope] if scope else ["user", "system"]


def _show(unit: str, scope: str) -> dict[str, str]:
    _, out, _ = _run(["systemctl", f"--{scope}", "show", f"--property={','.join(FIELDS)}", "--", unit])
    pairs = (ln.partition("=") for ln in out.splitlines())
    return {key: redact(strip_control(value)) for key, sep, value in pairs if sep}


def unit_status(unit: str, *, scope: str | None = None, lines: int = 200, show: int = 20) -> dict[str, Any]:
    """Facts and compacted journal of one unit; `found` is False when no manager knows it."""
    if not UNIT_RE.fullmatch(unit):
        raise ValueError(f"not a unit name: {strip_control(unit)[:80]!r}")
    info: dict[str, str] = {}
    used = ""
    for used in _scopes(scope):
        info = _show(unit, used)
        if info.get("LoadState", "not-found") != "not-found":
            break
    else:
        return {"found": False, "unit": unit, "text": ""}

    name = info.get("Id") or unit
    code, raw, err = _run([
        "journalctl", f"--{used}", f"--unit={name}", f"--lines={max(1, lines)}",
        "--output=short-iso", "--no-pager", "--quiet",
    ])
    raw_tokens = len(raw) // 4
    raw = STAMP_RE.sub(r"\1 ", raw)
    log = compact_log(raw, context=2, max_lines=max(1, show))
    if log["mode"] == "head-tail":  # nothing went wrong: only the newest lines matter
        log = compact_log("\n".join(raw.splitlines()[-min(10, max(1, show)):]), max_lines=max(1, show))

    state = f"{info.get('ActiveState', '?')} ({info.get('SubState', '?')})"
    since = info.get("ActiveEnterTimestamp" if info.get("ActiveState") == "active" else "InactiveEnterTimestamp")
    head = [f"{name} [{used}] {state}" + (f" since {since}" if since else "")]
    if info.get("Description") and info["Description"] != name:
        head.append(f"  {info['Description']}")
    facts = []
    if info.get("LoadState") != "loaded":
        facts.append(f"load {info.get('LoadState')}")
    if info.get("UnitFileState"):
        facts.append(info["UnitFileState"])
    if info.get("Result") not in (None, "", "success"):
        facts.append(f"result {info['Result']}")
    if info.get("ExecMainStatus") not in (None, "", "0"):
        facts.append(f"exit status {info['ExecMainStatus']}")
    if info.get("NRestarts") not in (None, "", "0"):
        facts.append(f"{info['NRestarts']} restarts")
    if info.get("MainPID") not in (None, "", "0"):
        facts.append(f"pid {info['MainPID']}")
    if info.get("MemoryCurrent", "").isdigit() and len(info["MemoryCurrent"]) < 16:  # 2^64-1 means unknown
        facts.append(f"{int(info['MemoryCurrent']) // 1_000_000} MB")
    if info.get("LastTriggerUSec"):
        facts.append(f"last run {info['LastTriggerUSec']}")
    if info.get("NextElapseUSecRealtime"):
        facts.append(f"next run {info['NextElapseUSecRealtime']}")
    if facts:
        head.append("  " + ", ".join(facts))
    count = len(raw.splitlines())
    if count:
        what = f"{log['error_hits']} error lines" if log["error_hits"] else "no errors"
        head.append(f"# last {count} log lines, {what}")
    elif code or err.strip():
        head.append(f"# log not readable: {redact(strip_control(err.strip().splitlines()[0]))[:200] if err.strip() else f'exit {code}'}")
    else:
        head.append("# no log lines")
    return {
        "found": True, "unit": name, "scope": used, "state": info, "log_lines": count,
        "error_lines": log["error_hits"], "log": log["text"], "raw_tokens": raw_tokens,
        "text": "\n".join(head) + "\n" + log["text"],
    }


def failed_units(scope: str | None = None) -> dict[str, Any]:
    """Failed units per manager. A manager that does not answer is named, not skipped in silence."""
    rows: list[dict[str, str]] = []
    problems: list[str] = []
    for used in _scopes(scope):
        code, out, err = _run([
            "systemctl", f"--{used}", "list-units", "--state=failed", "--all", "--plain", "--no-legend", "--no-pager", "--full",
        ])
        if code:
            first = err.strip().splitlines()[:1]
            problems.append(f"{used}: {strip_control(first[0])[:200] if first else f'exit {code}'}")
        for ln in out.splitlines():
            words = redact(strip_control(ln)).split(None, 4)
            if len(words) >= 4:
                rows.append({"unit": words[0], "scope": used, "description": words[4] if len(words) > 4 else ""})
    text = [f"{r['unit']} [{r['scope']}] {r['description']}".rstrip() for r in rows]
    return {
        "failed": rows, "problems": problems,
        "text": "".join(f"{ln}\n" for ln in [f"# {len(rows)} failed unit{'' if len(rows) == 1 else 's'}", *text]),
    }


def cli_args(p: Any) -> None:
    p.add_argument("unit", nargs="?", help="Unit name, with or without .service (default: list failed units)")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--user", dest="scope", action="store_const", const="user", help="Only the user manager")
    where.add_argument("--system", dest="scope", action="store_const", const="system", help="Only the system manager")
    p.add_argument("-n", "--lines", type=int, default=200, help="Log lines read (default: 200)")
    p.add_argument("-m", "--max-lines", type=int, default=20, help="Log lines shown (default: 20)")
    p.add_argument("--json", action="store_true")


def cli_run(args: Any) -> int:
    try:
        if args.unit:
            res = unit_status(args.unit, scope=args.scope, lines=args.lines, show=args.max_lines)
        else:
            res = failed_units(args.scope)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"bag svc: {exc}", file=sys.stderr)
        return 2
    if args.unit:
        args.plain_tokens = res.get("raw_tokens")
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "text"}, indent=2))
    else:
        print(res["text"], end="")
    for problem in res.get("problems", []):
        print(f"bag svc: {problem}", file=sys.stderr)
    if res.get("found") is False:
        print(f"bag svc: no unit named {args.unit}", file=sys.stderr)
        return 1
    return 2 if res.get("problems") else 0
