"""Multi-machine Linux fleet health, least-loaded host picker, and safe rsync helper (`bag fleet`).

Designed for people running 2-6 Linux boxes (desktop, archive server, build box, laptop):
  - Probes local + configured ssh_hosts in parallel (2s timeout, skips asleep hosts, no WoL)
  - Reports load average, CPU count, free RAM, disk usage %, and optional GPU busy/temp
  - Picks the least-loaded awake machine for heavy compiles or media jobs
  - Safe rsync distribution with --dry-run default and automatic secret/cache exclusions
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import load_config
from .safety import SECRET_GLOBS, python_cmd, safe_ssh_target

SYNC_EXCLUDES = [
    ".git/", "__pycache__/", ".pytest_cache/", ".venv/", "venv/", "node_modules/",
    "*.bak", "*.swp", ".DS_Store", *SECRET_GLOBS,
]

PROBE_PY = r"""
import json, os, shutil, subprocess
from pathlib import Path

load1, load5, _ = os.getloadavg()
cpus = os.cpu_count() or 1
mem_total = mem_avail = 0
try:
    for ln in Path("/proc/meminfo").read_text().splitlines():
        if ln.startswith("MemTotal:"):
            mem_total = int(ln.split()[1]) // 1024
        elif ln.startswith("MemAvailable:"):
            mem_avail = int(ln.split()[1]) // 1024
except OSError:
    pass

du = shutil.disk_usage("/")
disk_pct = round((du.used / max(1, du.total)) * 100.0, 1)
data_pct = None
if Path("/data").is_dir():
    ddu = shutil.disk_usage("/data")
    data_pct = round((ddu.used / max(1, ddu.total)) * 100.0, 1)

gpu = None
for card in sorted(Path("/sys/class/drm").glob("card[0-9]/device/gpu_busy_percent")):
    try:
        gpu = f"AMD {card.read_text().strip()}%"
        break
    except OSError:
        pass
if gpu is None and shutil.which("nvidia-smi"):
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
            text=True, timeout=2,
        ).strip().splitlines()[0]
        util, temp = [x.strip() for x in out.split(",")[:2]]
        gpu = f"NVIDIA {util}% {temp}C"
    except Exception:
        pass

print(json.dumps({
    "online": True,
    "load1": round(load1, 2),
    "load5": round(load5, 2),
    "cpus": cpus,
    "load_ratio": round(load1 / max(1, cpus), 3),
    "mem_total_mb": mem_total,
    "mem_avail_mb": mem_avail,
    "root_disk_pct": disk_pct,
    "data_disk_pct": data_pct,
    "gpu": gpu,
}))
"""


def _probe_local(host_name: str) -> dict[str, Any]:
    try:
        r = subprocess.run([*python_cmd(), "-"], input=PROBE_PY, capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            data["host"] = host_name
            data["local"] = True
            return data
    except Exception as exc:
        return {"host": host_name, "local": True, "online": False, "error": str(exc)}
    return {"host": host_name, "local": True, "online": False}


def _probe_ssh(host_name: str, ssh_target: str, timeout_sec: int) -> dict[str, Any]:
    if not safe_ssh_target(ssh_target):
        return {"host": host_name, "ssh_target": ssh_target, "local": False, "online": False,
                "error": "bad ssh_target in config"}
    try:
        r = subprocess.run(
            [
                "ssh", "-o", f"ConnectTimeout={int(timeout_sec)}",
                "-o", "BatchMode=yes", "--", ssh_target,
                "nice", "-n", "19", "python3", "-I", "-",
            ],
            input=PROBE_PY, capture_output=True, text=True, timeout=max(5, timeout_sec + 4),
        )
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            data["host"] = host_name
            data["ssh_target"] = ssh_target
            data["local"] = False
            return data
    except Exception:
        pass
    return {"host": host_name, "ssh_target": ssh_target, "local": False, "online": False}


def probe_fleet(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    cfg = cfg or load_config()
    lcfg = cfg["locations"]
    local_host = str(lcfg.get("local_host") or "local")
    timeout_sec = int(lcfg.get("ssh_timeout_sec") or 2)
    ssh_hosts = lcfg.get("ssh_hosts") or []

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, 1 + len(ssh_hosts))) as pool:
        futs = [pool.submit(_probe_local, local_host)]
        for h in ssh_hosts:
            hname = str(h.get("name") or h.get("ssh_target") or "")
            target = str(h.get("ssh_target") or hname)
            if target:
                futs.append(pool.submit(_probe_ssh, hname, target, timeout_sec))
        for fut in futs:
            results.append(fut.result())
    return results


def _num(value: Any, default: float) -> float:
    """A reading of 0 is a real reading (an idle box); only a missing one gets the default."""
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def pick_best_host(rows: list[dict[str, Any]], *, min_free_mb: int = 1024) -> dict[str, Any] | None:
    """Pick the least-loaded awake host with enough free RAM and headroom on /.

    When no awake host meets the limits, the best of the rest is returned with
    `"meets_min": False` so the caller can say so instead of presenting it as a fit.
    """
    meets = True
    candidates = [
        r for r in rows
        if r.get("online")
        and _num(r.get("mem_avail_mb"), 0) >= min_free_mb
        and _num(r.get("root_disk_pct"), 100.0) < 95.0
    ]
    if not candidates:
        meets = False
        candidates = [r for r in rows if r.get("online")]
    if not candidates:
        return None
    # Lower score = better (load per core minus bonus for ample free RAM)
    candidates.sort(key=lambda r: (
        _num(r.get("load_ratio"), 99.0) - min(0.25, (_num(r.get("mem_avail_mb"), 0) / 32768.0) * 0.25),
        -int(_num(r.get("cpus"), 1)),
    ))
    return {**candidates[0], "meets_min": meets}


def sync_to_fleet(
    src: Path,
    remote_dest: str,
    cfg: dict[str, Any] | None = None,
    *,
    apply: bool = False,
    hosts: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Sync a clean directory/file to awake SSH hosts via rsync (dry-run by default)."""
    if not shutil.which("rsync"):
        raise RuntimeError("rsync is not installed on PATH")
    cfg = cfg or load_config()
    lcfg = cfg["locations"]
    timeout_sec = int(lcfg.get("ssh_timeout_sec") or 2)
    ssh_hosts = lcfg.get("ssh_hosts") or []
    wanted = set(hosts) if hosts else None

    out: list[dict[str, Any]] = []
    for h in ssh_hosts:
        hname = str(h.get("name") or h.get("ssh_target") or "")
        target = str(h.get("ssh_target") or hname)
        if wanted and hname not in wanted and target not in wanted:
            continue
        if not safe_ssh_target(target):
            out.append({"host": hname, "target": target, "applied": apply, "ok": False,
                        "returncode": 2, "stderr": "bad ssh_target in config"})
            continue
        cmd = [
            "rsync", "-az", "--stats",
            "-e", f"ssh -o ConnectTimeout={timeout_sec} -o BatchMode=yes",
        ]
        if not apply:
            cmd.append("--dry-run")
        for ex in SYNC_EXCLUDES:
            cmd.extend(["--exclude", ex])
        src_arg = str(src) + ("/" if src.is_dir() else "")
        cmd.extend(["--", src_arg, f"{target}:{remote_dest}"])
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=120)
        except subprocess.TimeoutExpired:
            out.append({"host": hname, "target": target, "applied": apply, "ok": False,
                        "returncode": 124, "stderr": "rsync timed out after 120s"})
            continue
        out.append({
            "host": hname,
            "target": target,
            "applied": apply,
            "ok": r.returncode == 0,
            "returncode": r.returncode,
            "stderr": (r.stderr or "").strip()[:300],
        })
    return out
