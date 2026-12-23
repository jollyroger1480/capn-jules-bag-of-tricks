"""Multi-machine Linux fleet health, timing-aware host picker, and safe rsync helper (`bag fleet`).

Designed for people running 2-6 Linux boxes (desktop, archive server, build box, laptop):
  - Probes local + configured ssh_hosts in parallel (2s timeout, skips asleep hosts, no WoL)
  - Reports load average, CPU count, free RAM, disk usage %, optional GPU busy/temp, and active timing sessions
  - Follows the shared benchmark timing rule: never disturbs a host holding an exclusive timing lock,
    an active drain referee unit, or a live referee/triage timing process (waiting canary units stay eligible)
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

EX_TEMPFAIL = 75

SYNC_EXCLUDES = [
    ".git/", "__pycache__/", ".pytest_cache/", ".venv/", "venv/", "node_modules/",
    "*.bak", "*.swp", ".DS_Store", *SECRET_GLOBS,
]


def held_timing_lock(paths: list[str] | tuple[str, ...], locks_text: str | None = None) -> str | None:
    """First path in `paths` currently holding an exclusive WRITE flock in /proc/locks (never takes the lock).

    Shared READ locks (used by background test/build runners to keep timing out) do NOT count as timing.
    """
    if not paths:
        return None
    if locks_text is None:
        try:
            locks_text = Path("/proc/locks").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    rows = [line.split() for line in locks_text.splitlines()]
    held = {row[5] for row in rows if "->" not in row and len(row) > 5 and row[3] == "WRITE"}
    for raw in paths:
        try:
            st = os.stat(os.path.expanduser(raw))
        except OSError:
            continue
        if f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}" in held:
            return raw
    return None


def active_timing_unit(units: dict[str, str] | None, drain_units: list[str] | tuple[str, ...]) -> str | None:
    """First drain unit that is active or activating. Canary units are omitted because waiting canaries hold no box."""
    if not units or not drain_units:
        return None
    for unit in drain_units:
        if units.get(unit) in ("active", "activating"):
            return f"{unit} active"
    return None


def process_timing_reason(
    argv_list: list[list[str]],
    loops: list[str] | tuple[str, ...],
    tools: list[str] | tuple[str, ...],
) -> str | None:
    """Check live process argv lists for drain loops or active referee/triage timing runs."""
    loop_set = set(loops)
    tool_low = tuple(t.lower() for t in tools if t)
    if loop_set:
        for argv in argv_list:
            for arg in argv[:2]:
                base = os.path.basename(arg)
                if base in loop_set:
                    return f"{base} running"
    if tool_low:
        for argv in argv_list:
            if not argv or not os.path.basename(argv[0]).lower().startswith("python"):
                continue
            if any(tok.endswith(".canary") for tok in argv):
                continue
            low = " ".join(argv).lower()
            if not any(t in low for t in tool_low):
                continue
            sub = next((tok for tok in argv if tok in ("referee", "triage")), "")
            if not sub:
                continue
            cfg_stem = ""
            for idx, tok in enumerate(argv[:-1]):
                if tok == "--config":
                    cfg_stem = os.path.basename(argv[idx + 1])
                    if cfg_stem.endswith(".toml"):
                        cfg_stem = cfg_stem[:-5]
            if sub == "triage" or cfg_stem.endswith("-triage"):
                return "triage running"
            return "referee running"
    return None


def timing_session(
    fleet_cfg: dict[str, Any] | None,
    *,
    locks_text: str | None = None,
    units: dict[str, str] | None = None,
    argv_list: list[list[str]] | None = None,
) -> str | None:
    """Why a host must be left undisturbed for timing right now, or None."""
    fcfg = fleet_cfg or {}
    if held_timing_lock(tuple(fcfg.get("timing_locks") or ()), locks_text=locks_text):
        return "referee lock held"
    if reason := active_timing_unit(units, tuple(fcfg.get("timing_units") or ())):
        return reason
    return process_timing_reason(
        argv_list or [],
        tuple(fcfg.get("timing_loops") or ()),
        tuple(fcfg.get("timing_tools") or ()),
    )


PROBE_TEMPLATE = r"""
import json, os, shutil, subprocess
from pathlib import Path

FLEET_CFG = __FLEET_CFG_JSON__

def _timing_reason(fcfg):
    locks = fcfg.get("timing_locks") or []
    if locks:
        try:
            rows = [ln.split() for ln in Path("/proc/locks").read_text(errors="replace").splitlines()]
            held = {r[5] for r in rows if "->" not in r and len(r) > 5 and r[3] == "WRITE"}
            for raw in locks:
                try:
                    st = os.stat(os.path.expanduser(raw))
                except OSError:
                    continue
                if f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}" in held:
                    return "referee lock held"
        except OSError:
            pass
    units = fcfg.get("timing_units") or []
    if units:
        try:
            txt = subprocess.run(
                ["systemctl", "--user", "show", "-p", "Id,LoadState,ActiveState", *units],
                capture_output=True, text=True, timeout=3, check=True,
            ).stdout
            for blk in txt.strip().split(chr(10) + chr(10)):
                u = dict(ln.split("=", 1) for ln in blk.splitlines() if "=" in ln)
                if u.get("LoadState") == "loaded" and u.get("ActiveState") in ("active", "activating"):
                    return f"{u['Id']} active"
        except Exception:
            pass
    loops = set(fcfg.get("timing_loops") or [])
    tools = tuple(t.lower() for t in (fcfg.get("timing_tools") or []) if t)
    if loops or tools:
        argv_list = []
        try:
            for name in os.listdir("/proc"):
                if not name.isdigit():
                    continue
                try:
                    stat_txt = Path(f"/proc/{name}/stat").read_text(errors="replace")
                    fields = stat_txt.rpartition(")")[2].split()
                    if not fields or fields[0] in "ZTX":
                        continue
                    raw = Path(f"/proc/{name}/cmdline").read_text(errors="replace").rstrip(chr(0))
                    if raw:
                        argv_list.append(raw.split(chr(0)))
                except OSError:
                    continue
        except OSError:
            pass
        for argv in argv_list:
            for a in argv[:2]:
                b = os.path.basename(a)
                if b in loops:
                    return f"{b} running"
        if tools:
            for argv in argv_list:
                if not argv or not os.path.basename(argv[0]).lower().startswith("python"):
                    continue
                if any(tok.endswith(".canary") for tok in argv):
                    continue
                low = " ".join(argv).lower()
                if not any(t in low for t in tools):
                    continue
                sub = next((tok for tok in argv if tok in ("referee", "triage")), "")
                if not sub:
                    continue
                stem = ""
                for idx, tok in enumerate(argv[:-1]):
                    if tok == "--config":
                        stem = os.path.basename(argv[idx + 1])
                        if stem.endswith(".toml"):
                            stem = stem[:-5]
                return "triage running" if (sub == "triage" or stem.endswith("-triage")) else "referee running"
    return None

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
    "timing": _timing_reason(FLEET_CFG),
}))
"""


def _build_probe_py(fleet_cfg: dict[str, Any] | None = None) -> str:
    safe_cfg = {
        "timing_locks": list((fleet_cfg or {}).get("timing_locks") or []),
        "timing_units": list((fleet_cfg or {}).get("timing_units") or []),
        "timing_loops": list((fleet_cfg or {}).get("timing_loops") or []),
        "timing_tools": list((fleet_cfg or {}).get("timing_tools") or []),
    }
    return PROBE_TEMPLATE.replace("__FLEET_CFG_JSON__", repr(safe_cfg))


PROBE_PY = _build_probe_py()


def _probe_local(host_name: str, fleet_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    script = _build_probe_py(fleet_cfg)
    try:
        r = subprocess.run([*python_cmd(), "-"], input=script, capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            data["host"] = host_name
            data["local"] = True
            return data
    except Exception as exc:
        return {"host": host_name, "local": True, "online": False, "error": str(exc)}
    return {"host": host_name, "local": True, "online": False}


def _probe_ssh(host_name: str, ssh_target: str, timeout_sec: int, fleet_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    if not safe_ssh_target(ssh_target):
        return {"host": host_name, "ssh_target": ssh_target, "local": False, "online": False,
                "error": "bad ssh_target in config"}
    script = _build_probe_py(fleet_cfg)
    try:
        r = subprocess.run(
            [
                "ssh", "-o", f"ConnectTimeout={int(timeout_sec)}",
                "-o", "BatchMode=yes", "--", ssh_target,
                "nice", "-n", "19", "python3", "-I", "-",
            ],
            input=script, capture_output=True, text=True, timeout=max(5, timeout_sec + 4),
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
    fcfg = cfg.get("fleet") or {}
    local_host = str(lcfg.get("local_host") or "local")
    timeout_sec = int(lcfg.get("ssh_timeout_sec") or 2)
    ssh_hosts = lcfg.get("ssh_hosts") or []

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, 1 + len(ssh_hosts))) as pool:
        futs = [pool.submit(_probe_local, local_host, fcfg)]
        for h in ssh_hosts:
            hname = str(h.get("name") or h.get("ssh_target") or "")
            target = str(h.get("ssh_target") or hname)
            if target:
                futs.append(pool.submit(_probe_ssh, hname, target, timeout_sec, fcfg))
        for fut in futs:
            results.append(fut.result())
    return results


def _num(value: Any, default: float) -> float:
    """A reading of 0 is a real reading (an idle box); only a missing one gets the default."""
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def timing_blocked(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Online hosts blocked by timing when at least one host is online and every online host is timing."""
    online = [r for r in rows if r.get("online")]
    if not online:
        return []
    if all(r.get("timing") for r in online):
        return online
    return []


def pick_best_host(rows: list[dict[str, Any]], *, min_free_mb: int = 1024) -> dict[str, Any] | None:
    """Pick the least-loaded awake host that is not in a timing session and has room.

    A host with `timing` set is never picked, not even as a `meets_min=False` fallback.
    When awake non-timing hosts exist but none meet `min_free_mb` / disk limits, the best
    of the rest is returned with `"meets_min": False`.
    """
    eligible = [r for r in rows if r.get("online") and not r.get("timing")]
    if not eligible:
        return None
    meets = True
    candidates = [
        r for r in eligible
        if _num(r.get("mem_avail_mb"), 0) >= min_free_mb
        and _num(r.get("root_disk_pct"), 100.0) < 95.0
    ]
    if not candidates:
        meets = False
        candidates = eligible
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
