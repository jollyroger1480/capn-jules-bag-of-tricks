"""What `bag fleet status` and `bag fleet diff` print.

`diff` compares the checksums of one file or folder on every host with the copy on this
machine. It reads only. A host in a timing session hashes at most TIMING_MAX_BYTES, so a
benchmark there is not disturbed. Secret files are left out and counted.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from .fleet_ops import TIMING_PY, ask_fleet, fill_config, fleet_hosts
from .safety import SECRET_GLOBS, is_secret_name, strip_control

DISK_WARN_PCT = 90
HEAT_WARN_C = 85
LINK_MIN_MBPS = 1000
TIMING_MAX_BYTES = 50_000_000  # a fraction of a second of one core
MAX_BYTES = 1_000_000_000
MAX_FILES = 20_000
SKIP_DIRS = (".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tokensave", "node_modules",
             ".venv", "venv", "target")


# --- status ----------------------------------------------------------------------

def warnings_of(row: dict[str, Any]) -> list[str]:
    """What needs a look on one host that answered."""
    out = [f"disk {mount} {pct:g}% full" for mount, pct in (row.get("disks") or {}).items() if pct >= DISK_WARN_PCT]
    out += [f"{nic} runs at {speed} Mb/s" for nic, speed in (row.get("links") or {}).items()
            if isinstance(speed, int) and speed < LINK_MIN_MBPS]
    if (row.get("cpu_temp_c") or 0) >= HEAT_WARN_C:
        out.append(f"CPU at {row['cpu_temp_c']}C")
    if row.get("mem_total_mb") and row["mem_avail_mb"] < 0.05 * row["mem_total_mb"]:
        out.append("RAM nearly full")
    if row.get("swap_total_mb") and row["swap_free_mb"] < 0.25 * row["swap_total_mb"]:
        out.append(f"swap {100 - 100 * row['swap_free_mb'] // row['swap_total_mb']}% used")
    if failed := row.get("failed_units"):
        out.append(f"failed: {', '.join(failed[:6])}" + (f" and {len(failed) - 6} more" if len(failed) > 6 else ""))
    return [strip_control(w) for w in out]


def render_status(rows: list[dict[str, Any]]) -> str:
    width = max((len(r["host"]) for r in rows), default=0)
    lines = []
    for r in rows:
        name = r["host"].ljust(width)
        if not r.get("online"):
            state = "ssh works, no probe" if r.get("reachable") else "OFFLINE"
            lines.append(f"{name}  {state}" + (f" ({r['error']})" if r.get("error") else ""))
            continue
        parts = [f"load {r['load1']:g}/{r['cpus']}", f"RAM {r['mem_avail_mb'] / 1024:.1f} of {r['mem_total_mb'] / 1024:.0f}G free"]
        if r.get("swap_total_mb"):
            parts.append(f"swap {r['swap_free_mb'] / 1024:.1f} of {r['swap_total_mb'] / 1024:.0f}G free")
        parts.append(f"/ {r['root_disk_pct']:g}%")
        if r.get("data_disk_pct") is not None:
            parts.append(f"/data {r['data_disk_pct']:g}%")
        parts += [f"{v} Mb/s" if isinstance(v, int) else v or "link speed unknown" for v in (r.get("links") or {}).values()]
        if r.get("cpu_temp_c") is not None:
            parts.append(f"{r['cpu_temp_c']}C")
        if r.get("gpu"):
            parts.append(f"GPU {r['gpu']}")
        if r.get("timing"):
            parts.append(f"TIMING ({r['timing']})")
        lines.append(f"{name}  " + " | ".join(parts))
        lines += [f"{'':{width}}  ! {w}" for w in warnings_of(r)]
    return "".join(f"{ln}\n" for ln in lines)


def render_pick_table(ranked: list[dict[str, Any]]) -> str:
    """Render ranked candidate hosts from `rank_hosts` as an aligned table."""
    if not ranked:
        return "No hosts configured.\n"
    cells: list[tuple[str, str, str, str, str, str]] = []
    for r in ranked:
        rank_s = str(r.get("rank", "-"))
        host_s = strip_control(str(r.get("host", "?")))
        if r.get("online"):
            load_s = f"{float(r['load1']):.2f}/{r['cpus']}c" if r.get("load1") is not None and r.get("cpus") is not None else "-"
            ram_s = f"{int(r['mem_avail_mb'])} MB" if r.get("mem_avail_mb") is not None else "-"
            disk_s = f"{float(r['root_disk_pct']):.1f}%" if r.get("root_disk_pct") is not None else "-"
        else:
            load_s = ram_s = disk_s = "-"
        reason_s = strip_control(str(r.get("reason") or ""))
        cells.append((rank_s, host_s, load_s, ram_s, disk_s, reason_s))

    w_rank = max(len("#"), *(len(c[0]) for c in cells))
    w_host = max(len("HOST"), *(len(c[1]) for c in cells))
    w_load = max(len("LOAD"), *(len(c[2]) for c in cells))
    w_ram = max(len("FREE RAM"), *(len(c[3]) for c in cells))
    w_disk = max(len("DISK /"), *(len(c[4]) for c in cells))

    header = f"{'#':<{w_rank}}  {'HOST':<{w_host}}  {'LOAD':<{w_load}}  {'FREE RAM':>{w_ram}}  {'DISK /':>{w_disk}}  REASON"
    lines = [header]
    for rk, hs, ld, rm, dk, rsn in cells:
        lines.append(f"{rk:<{w_rank}}  {hs:<{w_host}}  {ld:<{w_load}}  {rm:>{w_ram}}  {dk:>{w_disk}}  {rsn}".rstrip())
    return "".join(f"{ln}\n" for ln in lines)


# --- diff ------------------------------------------------------------------------

HASH_PY = TIMING_PY + r"""
import hashlib
from fnmatch import fnmatch

ASK = __ASK__

def _scan():
    top = os.path.expanduser(ASK["path"])
    if not os.path.lexists(top):
        return {"missing": True}
    found, secret = [], 0
    if os.path.isdir(top):
        for folder, dirs, names in os.walk(top):
            for d in [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
                names.append(d)
            dirs[:] = [d for d in dirs if d not in ASK["skip"] and d not in names]
            for name in names:
                if any(fnmatch(name.lower(), g) for g in ASK["secret"]):
                    secret += 1
                else:
                    found.append(os.path.join(folder, name))
            if len(found) > ASK["max_files"]:
                return {"skipped": "more than %d files" % ASK["max_files"]}
    else:
        found = [top]
    size = sum(os.lstat(f).st_size for f in found if os.path.lexists(f))
    timing = _timing_reason(FLEET_CFG)
    if size > (ASK["timing_bytes"] if timing else ASK["max_bytes"]):
        return {"skipped": "%.1f MB is too much%s" % (size / 1e6, " during timing: " + timing if timing else "")}
    files = {}
    for f in found:
        try:
            if os.path.islink(f):
                digest = "link " + os.readlink(f)
            elif os.path.isfile(f):
                h = hashlib.sha256()
                with open(f, "rb") as fh:
                    for chunk in iter(lambda: fh.read(1 << 20), b""):
                        h.update(chunk)
                digest = h.hexdigest()
            else:
                continue
        except OSError as exc:
            digest = "unreadable: %s" % exc.strerror
        files["" if f == top else os.path.relpath(f, top)] = digest
    return {"files": files, "bytes": size, "secret_skipped": secret}

print(json.dumps({"online": True, **_scan()}))
"""


def _portable(path: str) -> str:
    """The path as the other hosts know it: below ~ when it is in this home folder."""
    full = os.path.abspath(os.path.expanduser(path))
    home = str(Path.home())
    return "~" + full[len(home):] if full == home or full.startswith(home + os.sep) else full


def diff_fleet(path: str, cfg: dict[str, Any], *, hosts: list[str] | None = None, limit_sec: float = 30) -> dict[str, Any]:
    """Compare one file or folder on every host with the copy here."""
    where = _portable(path)
    if is_secret_name(os.path.basename(where)):
        raise ValueError(f"{where} is a secret file; not read")
    if not os.path.lexists(os.path.expanduser(where)):
        raise ValueError(f"{where} does not exist on this machine")
    ask = {"path": where, "skip": SKIP_DIRS, "secret": SECRET_GLOBS, "max_files": MAX_FILES,
           "max_bytes": MAX_BYTES, "timing_bytes": TIMING_MAX_BYTES}
    script = fill_config(HASH_PY, cfg.get("fleet")).replace("__ASK__", repr(ask))
    listed = fleet_hosts(cfg, extra=True)
    if unknown := set(hosts or ()) - {name for name, _ in listed}:
        raise ValueError(f"unknown host: {', '.join(sorted(unknown))}")
    here, *rows = ask_fleet(
        cfg, [h for h in listed if h[1] is None or not hosts or h[0] in hosts], script, limit_sec=limit_sec)
    if "files" not in here:
        raise ValueError(f"{where} on this machine: {here.get('skipped') or here.get('error')}")
    mine = here["files"]
    out = []
    for r in rows:
        row: dict[str, Any] = {"host": r["host"]}
        if "files" in r:
            theirs = r["files"]
            row["differ"] = sorted(f for f in mine.keys() & theirs.keys() if mine[f] != theirs[f])
            row["missing"] = sorted(mine.keys() - theirs.keys())
            row["extra"] = sorted(theirs.keys() - mine.keys())
            row["state"] = "differs" if row["differ"] or row["missing"] or row["extra"] else "same"
            row["copy"] = hashlib.sha256(repr(sorted(theirs.items())).encode()).hexdigest()[:12]
        elif r.get("missing"):
            row["state"] = "missing"
        else:
            row["state"] = "not checked"
            row["why"] = r.get("skipped") or r.get("error") or "no answer"
        out.append(row)
    return {"path": where, "files": len(mine), "bytes": here["bytes"], "secret_skipped": here["secret_skipped"],
            "same": bool(out) and all(r["state"] == "same" for r in out), "hosts": out}


def render_diff(res: dict[str, Any], *, show: int = 8) -> str:
    left_out = f", {res['secret_skipped']} secret file(s) left out" if res["secret_skipped"] else ""
    lines = [f"{res['path']}: {res['files']} file(s), {res['bytes'] / 1e6:.2f} MB here{left_out}"]
    same = [r["host"] for r in res["hosts"] if r["state"] == "same"]
    if same:
        lines.append(f"same: {', '.join(same)}")
    copies: dict[str, list[str]] = {}
    for r in res["hosts"]:
        copies.setdefault(r.get("copy", r["host"]), []).append(r["host"])
    for r in res["hosts"]:
        if r["state"] == "differs":
            alike = copies[r["copy"]]
            if r["host"] != alike[0]:
                continue
            lines.append(f"DIFFERS on {', '.join(alike)}: {len(r['differ'])} changed, {len(r['missing'])} missing, {len(r['extra'])} extra")
            names = [f"  {sign} {f or res['path']}" for sign, key in (("~", "differ"), ("-", "missing"), ("+", "extra")) for f in r[key]]
            lines += names[:show] + ([f"  ... {len(names) - show} more"] if len(names) > show else [])
        elif r["state"] == "missing":
            lines.append(f"MISSING on {r['host']}")
        elif r["state"] == "not checked":
            lines.append(f"not checked: {r['host']} ({r['why']})")
    return "".join(f"{strip_control(ln)}\n" for ln in lines)
