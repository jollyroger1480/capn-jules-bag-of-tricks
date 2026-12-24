"""One page about a benchmark floor (`bag floor`), for floors laid out like perf_floor's.

Reads `floor.root` of the config: a folder per project with `ledger.jsonl`, `queue/`,
`board/`, `submit-gate.log`, and the checkout `wt/base`, plus `referee-order` and
`floor-sync.json` next to them. It only reads: no lock is taken and nothing is written.
With `floor.tools_dir` set (the folder that holds the `perf_floor` package), the order the
referee would really take comes from its own `drainorder --no-park`.
"""
from __future__ import annotations

import calendar
import json
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .safety import git_cmd, redact, strip_control

# Rows about writing and sorting patches. The rest say what the referee and the board decided.
NOT_A_VERDICT = {"attempt", "screen", "pregate", "pre-screen", "busy"}
SYNC_FINE = {"current", "updated", "none", "busy"}  # busy: files wait for the timing run to end
READ_STEP = 1 << 20


def _clean(value: Any, limit: int = 140) -> str:
    text = " ".join(strip_control(redact(str(value or ""))).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _age(epoch: Any) -> str:
    if not isinstance(epoch, (int, float)):
        return "?"
    minutes = max(0, int(time.time() - epoch)) // 60
    return f"{minutes}m" if minutes < 120 else f"{minutes // 60}h" if minutes < 2880 else f"{minutes // 1440}d"


def _row_epoch(row: dict[str, Any]) -> float | None:
    """`epoch`, else the older UTC stamp `ts`."""
    if isinstance(row.get("epoch"), (int, float)):
        return row["epoch"]
    try:
        return calendar.timegm(time.strptime(str(row.get("ts"))[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def last_verdicts(path: Path, count: int) -> list[dict[str, Any]]:
    """The newest `count` verdict rows, newest first. Reads the file from its end."""
    out: list[dict[str, Any]] = []
    try:
        with path.open("rb") as fh:
            at = fh.seek(0, os.SEEK_END)
            head = b""
            while at > 0 and len(out) < count:
                step = min(READ_STEP, at)
                at -= step
                fh.seek(at)
                head, *lines = (fh.read(step) + head).split(b"\n")
                for raw in reversed(lines if at else [head, *lines]):
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and row.get("verdict") and row["verdict"] not in NOT_A_VERDICT:
                        out.append(row)
                        if len(out) == count:
                            break
    except OSError:
        pass
    return out


def _tail(path: Path) -> dict[str, Any] | None:
    """Last line of a log and when it was written."""
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 8192))
            lines = fh.read().decode("utf-8", "replace").strip().splitlines()
            return {"epoch": os.fstat(fh.fileno()).st_mtime, "line": _clean(lines[-1], 200)} if lines else None
    except OSError:
        return None


def _accepted(state: Path, branch: str) -> dict[str, str]:
    try:
        r = subprocess.run(git_cmd(state / "wt" / "base", "log", "-1", "--format=%h%x00%ct%x00%s", branch, "--"),
                           capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    parts = r.stdout.strip().split("\0")
    return {"commit": parts[0], "epoch": int(parts[1]), "subject": _clean(parts[2], 70)} if len(parts) == 3 else {}


def _project(state: Path, branch: str, verdicts: int) -> dict[str, Any]:
    cards = Counter(str(card.get("state")) for path in (state / "board").glob("*.json")
                    if isinstance(card := _load(path), dict))
    return {
        "project": state.name,
        "floor": _accepted(state, branch),
        "queue": sum(1 for _ in (state / "queue").glob("*.claim.json")),
        "batch_pending": (state / "pending-batch.json").is_file(),
        "cards": dict(cards.most_common()),
        "verdicts": [{"epoch": _row_epoch(row), "verdict": _clean(row["verdict"], 30), "id": _clean(row.get("id"), 60),
                      "reason": _clean(row.get("reason"))} for row in last_verdicts(state / "ledger.jsonl", verdicts)],
        "submit_gate": _tail(state / "submit-gate.log"),
    }


def _next_up(tools: Path, root: Path, names: list[str]) -> list[str] | None:
    """The order the referee would take now, from perf_floor itself. None when it cannot say."""
    try:
        r = subprocess.run(
            [sys.executable or "python3", "-m", "perf_floor.drainorder", "--no-park", "--root", str(root), *names],
            cwd=tools, capture_output=True, text=True, errors="replace", timeout=20,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.split() if r.returncode == 0 else None


def floor_summary(fcfg: dict[str, Any], *, only: list[str] | None = None, verdicts: int = 3) -> dict[str, Any]:
    if not fcfg.get("root"):
        raise ValueError("no floor.root in config.json")
    root = Path(str(fcfg["root"])).expanduser()
    states = {p.parent.name: p.parent for p in sorted(root.glob("*/ledger.jsonl"))}
    if not states:
        raise ValueError(f"no projects (folders with a ledger.jsonl) in {root}")
    if unknown := set(only or ()) - set(states):
        raise ValueError(f"no project {', '.join(sorted(unknown))}; there are: {', '.join(states)}")
    try:
        text = (root / "referee-order").read_text(encoding="utf-8", errors="replace")
        listed = " ".join(ln.partition("#")[0] for ln in text.splitlines()).replace(",", " ").split()
    except OSError:
        listed = []
    order = [n for n in dict.fromkeys([*listed, *states]) if n in states]
    tools = Path(str(fcfg.get("tools_dir") or "")).expanduser()
    branch = str(fcfg.get("branch") or "floor")
    with ThreadPoolExecutor(max_workers=8) as pool:
        up = pool.submit(_next_up, tools, root, order) if (tools / "perf_floor" / "drainorder.py").is_file() else None
        projects = list(pool.map(lambda n: _project(states[n], branch, verdicts), [n for n in order if not only or n in only]))
        next_up = up.result() if up else None
    sync = _load(root / "floor-sync.json")
    problems = [
        {"copy": _clean(key, 60), "result": _clean(row.get("result"), 20), "epoch": row.get("at"), "detail": _clean(row.get("detail"))}
        for key, row in (sync if isinstance(sync, dict) else {}).items()
        if isinstance(row, dict) and row.get("result") not in SYNC_FINE and (not only or key.rpartition("/")[2] in only)
    ]
    return {"root": str(root), "referee_order": listed, "next_up": next_up, "projects": projects,
            "sync_known": isinstance(sync, dict), "sync_problems": problems}


def render(res: dict[str, Any]) -> str:
    lines = [f"Referee order: {' '.join(res['referee_order']) or 'not set'}"]
    if res["next_up"] is not None:
        lines.append(f"Has work now, in turn: {' '.join(res['next_up']) or 'nothing'}")
    if not res["sync_known"]:
        lines.append("Copies on the boxes: no floor-sync.json")
    elif not res["sync_problems"]:
        lines.append("Copies on the boxes: no problems")
    lines += [f"Copy {p['copy']}: {p['result']} {_age(p['epoch'])} ago, {p['detail']}" for p in res["sync_problems"]]
    for p in res["projects"]:
        floor = p["floor"]
        accepted = f"{floor['commit']} {_age(floor['epoch'])} old, {floor['subject']}" if floor else "no floor commit found"
        cards = ", ".join(f"{n} {state}" for state, n in p["cards"].items()) or "none"
        lines += ["", f"{p['project']}: {accepted}",
                  f"  queue {p['queue']}{' + a pending batch' if p['batch_pending'] else ''} | cards: {cards}"]
        lines += [f"  {_age(v['epoch']):>4} {v['verdict']}: {v['id']} {v['reason']}".rstrip() for v in p["verdicts"]]
        if gate := p["submit_gate"]:
            lines.append(f"  gate log {_age(gate['epoch'])} ago: {gate['line']}")
    return "".join(f"{ln}\n" for ln in lines)


def cli_args(p: Any) -> None:
    p.add_argument("project", nargs="*", help="Only these projects (default: all)")
    p.add_argument("-n", "--verdicts", type=int, default=3, help="Last verdicts per project (default: 3)")
    p.add_argument("--json", action="store_true")


def cli_run(args: Any, cfg: dict[str, Any]) -> int:
    try:
        res = floor_summary(cfg.get("floor") or {}, only=args.project, verdicts=max(1, args.verdicts))
    except ValueError as exc:
        print(f"bag floor: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if args.json else render(res), end="\n" if args.json else "")
    return 0
