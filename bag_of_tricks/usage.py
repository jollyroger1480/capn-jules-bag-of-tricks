"""Local usage counter behind `bag stats`.

Every finished command appends one short line to `usage.jsonl` in the cache directory:
time, command name, caller, milliseconds, tokens printed, tokens the plain way would have
printed (when the command knows), and exit code. Arguments, paths, and output are never
recorded, and nothing leaves the machine. BAG_NO_STATS=1 turns it off.

`record()` runs after the command has printed, so this module must stay cheap to import:
os and time only. `bag stats` loads the rest when it is asked for.
"""
from __future__ import annotations

import os
import time

# Checked in order. Agents start other agents and the variables pile up, so the ones
# usually started by another agent come before the ones that usually lead.
CALLER_ENV = (
    ("SWARM_LEAF", "swarm"),
    ("DEVIN_PROJECT_DIR", "devin"),
    ("GROK_AGENT", "grok"),
    ("ANTIGRAVITY_CONVERSATION_ID", "agy"),
    ("GEMINI_CLI", "gemini"),
    ("CODEX_SANDBOX", "codex"),
    ("CURSOR_AGENT", "cursor"),
    ("CLAUDECODE", "claude"),
)
MAX_BYTES = 1_000_000  # then the file becomes usage.jsonl.1, replacing the older one
# No agent reads more than about this from one file or command, so nothing saves more.
PLAIN_CAP = 25_000
NOT_COUNTED = frozenset({"stats"})


def _enabled() -> bool:
    return os.environ.get("BAG_NO_STATS", "").lower() in ("", "0", "false", "no")


def _path() -> str:
    # Same folder as config.get_cache_dir(), without loading config (json, hashlib).
    root = os.environ.get("BAG_OF_TRICKS_CACHE_DIR") or os.path.expanduser("~/.cache/bag-of-tricks")
    return os.path.join(root, "usage.jsonl")


def _word(raw: str) -> str:
    """A caller name safe to store: short, lower case, letters, digits and dashes."""
    kept = "".join(c for c in raw.lower()[:24] if c.isascii() and (c.isalnum() or c == "-"))
    return kept or "other"


def caller() -> str:
    """Who ran bag: BAG_CALLER, else a known agent's environment, else person or script."""
    env = os.environ
    if env.get("BAG_CALLER"):
        return _word(env["BAG_CALLER"])
    for var, name in CALLER_ENV:
        if env.get(var):
            return name
    for var in ("AI_AGENT", "AGENT"):  # "claude-code_2-1_agent" -> "claude-code"
        if env.get(var):
            return _word(env[var].split("_", 1)[0])
    try:
        return "person" if os.isatty(1) else "script"
    except OSError:
        return "script"


def record(command: str, seconds: float, out_chars: int, plain_tokens: int | None, code: int) -> None:
    """Append one line. Never raises: a full disk or a read-only home must not fail a command."""
    if command in NOT_COUNTED or not _enabled():
        return
    plain = "null" if plain_tokens is None else str(min(PLAIN_CAP, max(0, int(plain_tokens))))
    line = (
        f'{{"t":{int(time.time())},"cmd":"{command}","by":"{caller()}","ms":{round(seconds * 1000)},'
        f'"out":{(out_chars + 3) // 4},"plain":{plain},"exit":{int(code)}}}\n'
    )
    path = _path()
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        try:
            fd = os.open(path, flags, 0o600)
        except FileNotFoundError:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            fd = os.open(path, flags, 0o600)
        try:
            os.write(fd, line.encode("ascii"))
            mine = os.fstat(fd)
            if mine.st_size > MAX_BYTES and os.stat(path).st_ino == mine.st_ino:  # not rotated by another run
                os.replace(path, path + ".1")
        finally:
            os.close(fd)
    except OSError:
        pass


class CountingOut:
    """Stands in for sys.stdout and counts the characters written through it."""

    def __init__(self, stream: object) -> None:
        self._stream = stream
        self.chars = 0

    def write(self, text: str) -> int:
        self.chars += len(text)
        return self._stream.write(text)  # type: ignore[attr-defined]

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)


# --- bag stats -----------------------------------------------------------------

def _rows(since: float) -> list[dict]:
    import json

    rows: list[dict] = []
    path = _path()
    for name in (path + ".1", path):
        try:
            with open(name, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        if row["t"] >= since:
                            rows.append({
                                "cmd": str(row["cmd"]), "by": str(row["by"]), "ms": int(row["ms"]), "out": int(row["out"]),
                                "plain": None if row["plain"] is None else int(row["plain"]), "exit": int(row["exit"]),
                            })
                    except (ValueError, KeyError, TypeError):
                        continue  # a line cut short by a crash
        except OSError:
            continue
    return rows


def _total(name: str, rows: list[dict]) -> dict:
    known = [r for r in rows if r["plain"] is not None and r["exit"] == 0]
    plain = sum(r["plain"] for r in known)
    saved = sum(max(0, r["plain"] - r["out"]) for r in known)
    times = sorted(r["ms"] for r in rows)
    return {
        "name": name,
        "runs": len(rows),
        "median_ms": times[len(times) // 2] if times else 0,
        "out_tokens": sum(r["out"] for r in rows),
        "saved_tokens": saved if known else None,
        "saved_pct": round(100.0 * saved / plain, 1) if plain else None,
    }


def usage_stats(*, days: float = 30, by: str = "command") -> dict:
    """Totals per command or caller, most used first."""
    from .safety import strip_control

    rows = _rows(time.time() - days * 86400)
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(strip_control(row["cmd" if by == "command" else "by"]), []).append(row)
    table = sorted((_total(n, g) for n, g in groups.items()), key=lambda r: (-r["runs"], r["name"]))
    return {"days": days, "by": by, "enabled": _enabled(), "file": _path(), "rows": table, "total": _total("total", rows)}


def cli_args(p) -> None:  # noqa: ANN001 - argparse is not worth importing for a hint
    p.add_argument("--days", type=float, default=30, help="Look back N days (default: 30)")
    p.add_argument("--by", choices=["command", "caller"], default="command", help="Group rows (default: command)")
    p.add_argument("--json", action="store_true")


def cli_run(args) -> int:  # noqa: ANN001
    res = usage_stats(days=args.days, by=args.by)
    if args.json:
        import json

        print(json.dumps(res, indent=2))
        return 0
    if not res["enabled"]:
        print("# counting is off (BAG_NO_STATS is set)")
    if not res["rows"]:
        print(f"no bag runs recorded in the last {args.days:g} days")
        return 0
    print(f"{args.by:<12s}{'runs':>7s}{'median ms':>11s}{'tokens out':>12s}{'saved (est.)':>14s}{'saved %':>9s}")
    for row in [*res["rows"], res["total"]]:
        saved = "-" if row["saved_tokens"] is None else f"{row['saved_tokens']:,}"
        pct = "-" if row["saved_pct"] is None else f"{row['saved_pct']}%"
        print(f"{row['name'][:12]:<12s}{row['runs']:>7,d}{row['median_ms']:>11,d}{row['out_tokens']:>12,d}{saved:>14s}{pct:>9s}")
    return 0
