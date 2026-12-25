"""Multi-machine Linux fleet health, timing-aware host picker, and safe rsync helper (`bag fleet`).

Designed for people running 2-6 Linux boxes (desktop, archive server, build box, laptop):
  - Asks all hosts at once over one ssh connection each, with a hard time limit (no Wake-on-LAN)
  - Reports load, RAM, swap, disks, wired link speed, CPU heat, failed units, GPU, and timing sessions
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
import time
from pathlib import Path
from typing import Any

from .config import load_config
from .safety import SECRET_GLOBS, python_cmd, redact, safe_ssh_target, strip_control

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


# Scripts sent to a host start with this part: `_timing_reason(FLEET_CFG)` over there.
TIMING_PY = r"""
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
"""

PROBE_TEMPLATE = TIMING_PY + r"""
load1, load5, _ = os.getloadavg()
cpus = os.cpu_count() or 1
mem_total = mem_avail = swap_total = swap_free = 0
try:
    for ln in Path("/proc/meminfo").read_text().splitlines():
        if ln.startswith("MemTotal:"):
            mem_total = int(ln.split()[1]) // 1024
        elif ln.startswith(("MemFree:", "MemAvailable:")):  # WSL1 has no MemAvailable; it comes second
            mem_avail = int(ln.split()[1]) // 1024
        elif ln.startswith("SwapTotal:"):
            swap_total = int(ln.split()[1]) // 1024
        elif ln.startswith("SwapFree:"):
            swap_free = int(ln.split()[1]) // 1024
except OSError:
    pass

def _used_pct(path):  # as `df` counts it: blocks reserved for root are not free
    du = shutil.disk_usage(path)
    return round(100.0 * du.used / max(1, du.used + du.free), 1)

disk_pct = _used_pct("/")
data_pct = _used_pct("/data") if Path("/data").is_dir() else None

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

def _health():
    # Only for `bag fleet status`: other full disks, wired link speed, CPU heat, failed units.
    disks, seen = {}, set()
    for ln in Path("/proc/mounts").read_text(errors="replace").splitlines():
        dev, mount, fs = ln.split()[:3]
        if dev.startswith("/dev/") and dev not in seen and fs not in ("squashfs", "iso9660") and "/boot" not in mount:
            seen.add(dev)
            try:
                disks[mount.replace("\\040", " ")] = _used_pct(mount.replace("\\040", " "))
            except OSError:
                pass
    links = {}  # Mb/s; "wifi" for a wireless link, None for a card that does not say
    for nic in Path("/sys/class/net").iterdir():
        try:
            if not (nic / "device").exists() or (nic / "operstate").read_text().strip() != "up":
                continue
            wifi = (nic / "phy80211").exists() or (nic / "wireless").exists()
            links[nic.name] = "wifi" if wifi else None
            if not wifi and int((nic / "speed").read_text()) > 0:
                links[nic.name] = int((nic / "speed").read_text())
        except (OSError, ValueError):
            pass
    heat = []
    for chip in Path("/sys/class/hwmon").glob("hwmon*"):
        try:
            if (chip / "name").read_text().strip() in ("coretemp", "k10temp", "zenpower"):
                heat += [int(t.read_text()) // 1000 for t in chip.glob("temp*_input")]
        except (OSError, ValueError):
            pass
    env = {**os.environ, "LC_ALL": "C"}
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    asked, failed = [], []
    for scope in ("system", "user"):
        try:
            asked.append((scope, subprocess.Popen(
                ["systemctl", f"--{scope}", "--failed", "--plain", "--no-legend", "--no-pager"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, env=env)))
        except OSError:
            pass
    for scope, proc in asked:
        try:
            out = proc.communicate(timeout=3)[0]
        except subprocess.TimeoutExpired:
            proc.kill()
            failed.append(f"{scope}: systemctl gave no answer")
            continue
        failed += [("user:" if scope == "user" else "") + ln.split()[0] for ln in out.splitlines() if ln.strip()]
    return {"disks": disks, "links": links, "cpu_temp_c": max(heat, default=None), "failed_units": failed}

print(json.dumps({
    **(_health() if FLEET_CFG.get("health") else {}),
    "online": True,
    "load1": round(load1, 2),
    "load5": round(load5, 2),
    "cpus": cpus,
    "load_ratio": round(load1 / max(1, cpus), 3),
    "mem_total_mb": mem_total,
    "mem_avail_mb": mem_avail,
    "swap_total_mb": swap_total,
    "swap_free_mb": swap_free,
    "root_disk_pct": disk_pct,
    "data_disk_pct": data_pct,
    "gpu": gpu,
    "timing": _timing_reason(FLEET_CFG),
}))
"""


def fill_config(template: str, fleet_cfg: dict[str, Any] | None = None, *, health: bool = False) -> str:
    """A script for a host, with the timing rules of the config written into it."""
    safe_cfg = {
        "health": health,
        "timing_locks": list((fleet_cfg or {}).get("timing_locks") or []),
        "timing_units": list((fleet_cfg or {}).get("timing_units") or []),
        "timing_loops": list((fleet_cfg or {}).get("timing_loops") or []),
        "timing_tools": list((fleet_cfg or {}).get("timing_tools") or []),
    }
    return template.replace("__FLEET_CFG_JSON__", repr(safe_cfg))


_WINDOWS_NO_NICE = (
    "is not recognized as an internal or external command",
    "'nice' is not recognized",
    "not recognized as the name of a cmdlet",
)
_POSIX_NO_NICE = (
    "nice: not found",
    "nice: command not found",
    "nice: no such file or directory",
)


def missing_nice(stderr: str | None) -> str | None:
    """How ssh stderr shows that `nice` is missing: 'windows' for cmd.exe/PowerShell, 'posix' for a shell."""
    low = (stderr or "").lower()
    if any(hint in low for hint in _WINDOWS_NO_NICE):
        return "windows"
    if any(hint in low for hint in _POSIX_NO_NICE):
        return "posix"
    return None


def _ssh_argv(target: str, connect_sec: int, *, nice: bool = True) -> list[str]:
    cmd = ["ssh", "-o", f"ConnectTimeout={int(connect_sec)}", "-o", "BatchMode=yes", "--", target]
    if nice:
        cmd += ["nice", "-n", "19"]
    return [*cmd, "python3", "-I", "-"]


def _answer(r: subprocess.CompletedProcess[str], *, reachable: bool) -> dict[str, Any]:
    try:
        data = json.loads(r.stdout) if r.returncode == 0 else None
    except ValueError:
        data = None
    if isinstance(data, dict):
        return data
    said = strip_control(redact(" ".join((r.stderr or "").split())))[:120]
    return {"online": False, "reachable": reachable, "error": said or f"exit {r.returncode}"}


def ask_host(target: str | None, script: str, *, connect_sec: int = 2, limit_sec: float = 6) -> dict[str, Any]:
    """Run a Python script on a host (None: this one) and read the JSON object it prints.

    One ssh connection, and never longer than `limit_sec`. A host without an answer comes back
    as `online: False` and an `error`; `reachable: True` there means ssh itself worked.
    A Windows/non-POSIX ssh host (cmd.exe rejects `nice`) is marked `non_posix: True`.
    A POSIX host whose `nice` is missing is tried once more without `nice`.
    """
    if target is None:
        cmd = [*python_cmd(), "-"]
    elif not safe_ssh_target(target):
        return {"online": False, "error": "bad ssh_target in config"}
    else:
        deadline = time.monotonic() + limit_sec
        try:
            r = subprocess.run(
                _ssh_argv(target, connect_sec), input=script,
                capture_output=True, text=True, errors="replace", timeout=limit_sec,
            )
        except subprocess.TimeoutExpired:
            return {"online": False, "error": f"no answer in {limit_sec:g}s"}
        except OSError as exc:
            return {"online": False, "error": str(exc)}
        no_nice = missing_nice(r.stderr) if r.returncode != 0 else None
        if no_nice == "windows":
            return {"online": False, "reachable": True, "non_posix": True,
                    "error": "windows host: nice not supported"}
        if no_nice == "posix":
            left = deadline - time.monotonic()
            if left <= 0:
                return {"online": False, "error": f"no answer in {limit_sec:g}s"}
            try:
                r = subprocess.run(
                    _ssh_argv(target, connect_sec, nice=False), input=script,
                    capture_output=True, text=True, errors="replace", timeout=left,
                )
            except subprocess.TimeoutExpired:
                return {"online": False, "error": f"no answer in {limit_sec:g}s"}
            except OSError as exc:
                return {"online": False, "error": str(exc)}
        return _answer(r, reachable=r.returncode != 255)
    try:
        r = subprocess.run(cmd, input=script, capture_output=True, text=True, errors="replace", timeout=limit_sec)
    except subprocess.TimeoutExpired:
        return {"online": False, "error": f"no answer in {limit_sec:g}s"}
    except OSError as exc:
        return {"online": False, "error": str(exc)}
    return _answer(r, reachable=True)


def fleet_hosts(cfg: dict[str, Any], *, extra: bool = False) -> list[tuple[str, str | None]]:
    """(name, ssh target) of every host, this machine first with target None.

    `extra` adds `fleet.status_hosts`: hosts to look at that never get work or an index scan.
    """
    lcfg = cfg["locations"]
    hosts: dict[str, str | None] = {str(lcfg.get("local_host") or "local"): None}
    listed = [*(lcfg.get("ssh_hosts") or []), *((cfg.get("fleet") or {}).get("status_hosts") or [] if extra else [])]
    for h in listed:
        h = h if isinstance(h, dict) else {"ssh_target": h}
        name = str(h.get("name") or h.get("ssh_target") or "")
        if name:
            hosts.setdefault(name, str(h.get("ssh_target") or name))
    return list(hosts.items())


def ask_fleet(cfg: dict[str, Any], hosts: list[tuple[str, str | None]], script: str, *, limit_sec: float = 6) -> list[dict[str, Any]]:
    """`ask_host` on every host at once; the rows come back in the order of `hosts`."""
    connect = int(cfg["locations"].get("ssh_timeout_sec") or 2)

    def ask(host: tuple[str, str | None]) -> dict[str, Any]:
        name, target = host
        where = {"host": name, "local": target is None, **({"ssh_target": target} if target else {})}
        return {**ask_host(target, script, connect_sec=connect, limit_sec=limit_sec), **where}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        return list(pool.map(ask, hosts))


def probe_fleet(cfg: dict[str, Any] | None = None, *, health: bool = False, limit_sec: float = 6) -> list[dict[str, Any]]:
    """Load, memory, disks, and timing state of every host; `health` adds the slower checks and
    the hosts in `fleet.status_hosts`."""
    cfg = cfg or load_config()
    script = fill_config(PROBE_TEMPLATE, cfg.get("fleet"), health=health)
    return ask_fleet(cfg, fleet_hosts(cfg, extra=health), script, limit_sec=limit_sec)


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


def _host_score_key(r: dict[str, Any]) -> tuple[float, int]:
    return (
        _num(r.get("load_ratio"), 99.0) - min(0.25, (_num(r.get("mem_avail_mb"), 0) / 32768.0) * 0.25),
        -int(_num(r.get("cpus"), 1)),
    )


def _resource_shortfalls(r: dict[str, Any], *, min_free_mb: int) -> str:
    why: list[str] = []
    mem = _num(r.get("mem_avail_mb"), 0)
    disk = _num(r.get("root_disk_pct"), 100.0)
    if mem < min_free_mb:
        why.append(f"low RAM ({int(mem)} < {min_free_mb} MB)")
    if disk >= 95.0:
        why.append(f"disk / {disk:g}% full")
    return ", ".join(why)


def rank_hosts(rows: list[dict[str, Any]], *, min_free_mb: int = 1024) -> list[dict[str, Any]]:
    """Rank every probed host best-to-worst with load, free RAM, and pick/skip/lock reason."""
    ready: list[dict[str, Any]] = []
    low_room: list[dict[str, Any]] = []
    locked: list[dict[str, Any]] = []
    offline: list[dict[str, Any]] = []

    for r in rows:
        if not r.get("online"):
            offline.append(r)
        elif r.get("timing"):
            locked.append(r)
        elif _num(r.get("mem_avail_mb"), 0) >= min_free_mb and _num(r.get("root_disk_pct"), 100.0) < 95.0:
            ready.append(r)
        else:
            low_room.append(r)

    ready.sort(key=_host_score_key)
    low_room.sort(key=_host_score_key)
    locked.sort(key=_host_score_key)

    ranked: list[dict[str, Any]] = []
    for idx, r in enumerate(ready):
        picked = idx == 0
        ranked.append({
            **r,
            "rank": len(ranked) + 1,
            "picked": picked,
            "meets_min": True,
            "status": "picked" if picked else "eligible",
            "reason": "picked" if picked else "eligible",
        })
    for idx, r in enumerate(low_room):
        picked = not ready and idx == 0
        why = _resource_shortfalls(r, min_free_mb=min_free_mb)
        ranked.append({
            **r,
            "rank": len(ranked) + 1,
            "picked": picked,
            "meets_min": False,
            "status": "picked" if picked else "skipped",
            "reason": f"picked fallback ({why})" if picked else f"skipped: {why}",
        })
    for r in locked:
        ranked.append({
            **r,
            "rank": len(ranked) + 1,
            "picked": False,
            "meets_min": False,
            "status": "locked",
            "reason": f"locked: timing ({r['timing']})",
        })
    for r in offline:
        err = f" ({r['error']})" if r.get("error") else ""
        state = "non-POSIX host" if r.get("non_posix") else ("ssh works, no probe" if r.get("reachable") else "offline")
        why = state + err
        ranked.append({
            **r,
            "rank": len(ranked) + 1,
            "picked": False,
            "meets_min": False,
            "status": "offline",
            "reason": why,
        })
    return ranked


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
    candidates.sort(key=_host_score_key)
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
