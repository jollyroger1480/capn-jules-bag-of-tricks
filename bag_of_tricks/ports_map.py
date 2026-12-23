"""Local listening TCP ports, active processes, and GPU snapshot (`bag ports`).

Pure stdlib:
  - Listening TCP ports via `ss -tulpn` if available, else `/proc/net/tcp` + `/proc/net/tcp6`
  - Top N active CPU/RAM processes via `ps -eo pid,pcpu,pmem,etime,comm --sort=-pcpu`
  - Local AMD (`/sys/class/drm/card*/device/gpu_busy_percent`) or NVIDIA (`nvidia-smi`) GPU load
"""
from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_TOP_PROCS = 6
PROC_USER_RE = re.compile(r'users:\([^)]*?\("([^"]+)"[^)]*?pid=(\d+)')
KERNEL_COMM_PREFIXES = (
    "kworker", "ksoftirqd", "migration/", "rcu_", "watchdog", "cpuhp/", "irq/",
    "scsi_", "nvme_", "jbd2/", "dm_", "kcompactd", "khugepaged", "kswapd",
    "kthreadd", "mm_percpu_wq", "pool_workqueue", "bioset", "kblockd",
    "card", "writeback", "kintegrityd", "inet_frag_wq", "ext4-rsv",
)


def _split_addr_port(endpoint: str) -> tuple[str, int] | None:
    if ":" not in endpoint:
        return None
    addr, port_str = endpoint.rsplit(":", 1)
    if not port_str.isdigit():
        return None
    addr = addr.strip("[]")
    if addr.endswith("%lo"):
        addr = addr[:-3]
    return addr, int(port_str)


def _port_info_score(item: dict[str, Any]) -> int:
    return (1 if item.get("process") else 0) + (1 if item.get("pid") is not None else 0)


def _merge_port_entry(by_key: dict[tuple[str, int], dict[str, Any]], item: dict[str, Any]) -> None:
    key = (item["addr"], item["port"])
    existing = by_key.get(key)
    if existing is None or _port_info_score(item) > _port_info_score(existing):
        by_key[key] = item


def parse_ss_output(text: str) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("Netid"):
            continue
        parts = ln.split()
        if len(parts) < 5:
            continue
        proto, state, local = parts[0].lower(), parts[1].upper(), parts[4]
        if not proto.startswith("tcp") or state != "LISTEN":
            continue
        parsed = _split_addr_port(local)
        if parsed is None:
            continue
        addr, port = parsed
        pm = PROC_USER_RE.search(ln)
        proc_name = pm.group(1) if pm else ""
        pid = int(pm.group(2)) if pm else None
        _merge_port_entry(by_key, {"addr": addr, "port": port, "pid": pid, "process": proc_name})
    ports = list(by_key.values())
    ports.sort(key=lambda r: (r["port"], r["addr"]))
    return ports


def _decode_proc_hex_addr(hex_addr: str, is_v6: bool) -> str:
    try:
        if not is_v6 and len(hex_addr) == 8:
            raw = bytes.fromhex(hex_addr)[::-1]
            return str(ipaddress.IPv4Address(raw))
        if is_v6 and len(hex_addr) == 32:
            words = [bytes.fromhex(hex_addr[i : i + 8])[::-1] for i in range(0, 32, 8)]
            return str(ipaddress.IPv6Address(b"".join(words)))
    except ValueError as exc:
        logger.debug("Invalid /proc hex address %r (is_v6=%s): %s", hex_addr, is_v6, exc)
        return f"<?>{hex_addr}"
    logger.debug("Unexpected /proc hex address length for %r (is_v6=%s)", hex_addr, is_v6)
    return f"<?>{hex_addr}"


def _inode_to_proc(target_inodes: set[str] | None = None) -> dict[str, tuple[int, str]]:
    mapping: dict[str, tuple[int, str]] = {}
    if target_inodes is not None and not target_inodes:
        return mapping
    remaining = set(target_inodes) if target_inodes is not None else None
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return mapping
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        fd_dir = entry / "fd"
        if not fd_dir.is_dir():
            continue
        try:
            comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
            pid = int(entry.name)
            for fd in fd_dir.iterdir():
                try:
                    target = os.readlink(fd)
                except OSError as exc:
                    logger.debug("readlink failed for %s: %s", fd, exc)
                    continue
                if target.startswith("socket:[") and target.endswith("]"):
                    inode = target[8:-1]
                    if remaining is not None:
                        if inode in remaining:
                            mapping.setdefault(inode, (pid, comm))
                            remaining.discard(inode)
                            if not remaining:
                                return mapping
                    else:
                        mapping.setdefault(inode, (pid, comm))
        except (OSError, ValueError) as exc:
            logger.debug("Failed scanning /proc entry %s: %s", entry, exc)
            continue
    return mapping


def _collect_listening_inodes(text: str) -> set[str]:
    found: set[str] = set()
    for raw in text.splitlines()[1:]:
        parts = raw.split()
        if len(parts) >= 10 and parts[3].upper() == "0A":
            found.add(parts[9])
    return found


def parse_proc_net_tcp(text: str, *, is_v6: bool = False, inodes: dict[str, tuple[int, str]] | None = None) -> list[dict[str, Any]]:
    ports: list[dict[str, Any]] = []
    inode_map = inodes or {}
    for raw in text.splitlines()[1:]:
        parts = raw.split()
        if len(parts) < 10:
            continue
        local_hex, state, inode = parts[1], parts[3], parts[9]
        if state.upper() != "0A":
            continue
        if ":" not in local_hex:
            continue
        ip_hex, port_hex = local_hex.split(":", 1)
        try:
            port = int(port_hex, 16)
        except ValueError:
            continue
        addr = _decode_proc_hex_addr(ip_hex, is_v6=is_v6)
        pid_comm = inode_map.get(inode)
        ports.append({
            "addr": addr,
            "port": port,
            "pid": pid_comm[0] if pid_comm else None,
            "process": pid_comm[1] if pid_comm else "",
        })
    return ports


def list_listening_ports() -> tuple[list[dict[str, Any]], str]:
    if shutil.which("ss"):
        try:
            proc = subprocess.run(
                ["ss", "-tulpn"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if proc.returncode == 0:
                return parse_ss_output(proc.stdout), "ss"
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("ss -tulpn failed, falling back to /proc: %s", exc)

    proc_tables: list[tuple[str, bool]] = []
    target_inodes: set[str] = set()
    for fname, is_v6 in (("/proc/net/tcp", False), ("/proc/net/tcp6", True)):
        p = Path(fname)
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            logger.debug("Failed reading %s: %s", fname, exc)
            continue
        proc_tables.append((txt, is_v6))
        target_inodes.update(_collect_listening_inodes(txt))

    inodes = _inode_to_proc(target_inodes)
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for txt, is_v6 in proc_tables:
        for item in parse_proc_net_tcp(txt, is_v6=is_v6, inodes=inodes):
            _merge_port_entry(by_key, item)
    rows = list(by_key.values())
    rows.sort(key=lambda r: (r["port"], r["addr"]))
    return rows, "proc"


def parse_ps_output(text: str, *, top: int = DEFAULT_TOP_PROCS) -> list[dict[str, Any]]:
    procs: list[dict[str, Any]] = []
    for raw in text.splitlines()[1:]:
        parts = raw.split(None, 4)
        if len(parts) < 5:
            continue
        pid_s, cpu_s, mem_s, etime, comm = parts
        if not pid_s.isdigit():
            continue
        low_comm = comm.strip().lower()
        if low_comm == "ps" or low_comm.startswith(KERNEL_COMM_PREFIXES):
            continue
        try:
            cpu = float(cpu_s)
            mem = float(mem_s)
        except ValueError:
            continue
        if cpu < 0.05 and mem < 0.05:
            continue
        procs.append({
            "pid": int(pid_s),
            "cpu_pct": cpu,
            "mem_pct": mem,
            "etime": etime,
            "comm": comm.strip(),
        })
        if len(procs) >= max(1, top):
            break
    return procs


def list_top_processes(top: int = DEFAULT_TOP_PROCS) -> list[dict[str, Any]]:
    try:
        proc = subprocess.run(
            ["ps", "-eo", "pid,pcpu,pmem,etime,comm", "--sort=-pcpu"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if proc.returncode == 0:
            return parse_ps_output(proc.stdout, top=top)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("ps failed: %s", exc)
    return []


def probe_gpus() -> list[dict[str, Any]]:
    gpus: list[dict[str, Any]] = []
    drm = Path("/sys/class/drm")
    if drm.is_dir():
        for busy in sorted(drm.glob("card*/device/gpu_busy_percent")):
            card_dir = busy.parent
            try:
                with open(card_dir / "config", "rb") as fh:
                    if fh.read(4) == b"\xff\xff\xff\xff":
                        continue
            except OSError:
                pass
            try:
                pct = int(busy.read_text(encoding="utf-8", errors="ignore").strip())
            except (OSError, ValueError):
                continue
            info: dict[str, Any] = {
                "vendor": "amd",
                "name": card_dir.parent.name,
                "busy_pct": pct,
            }
            v_used = card_dir / "mem_info_vram_used"
            v_tot = card_dir / "mem_info_vram_total"
            try:
                if v_used.is_file() and v_tot.is_file():
                    info["vram_used_mb"] = round(int(v_used.read_text(encoding="utf-8").strip()) / (1024 * 1024))
                    info["vram_total_mb"] = round(int(v_tot.read_text(encoding="utf-8").strip()) / (1024 * 1024))
            except (OSError, ValueError) as exc:
                logger.debug("Failed reading AMD VRAM sysfs for %s: %s", card_dir, exc)
            gpus.append(info)

    if shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0:
                for ln in proc.stdout.splitlines():
                    cols = [c.strip() for c in ln.split(",")]
                    if len(cols) < 4:
                        continue
                    try:
                        gpus.append({
                            "vendor": "nvidia",
                            "name": cols[0],
                            "busy_pct": int(float(cols[1])),
                            "vram_used_mb": int(float(cols[2])),
                            "vram_total_mb": int(float(cols[3])),
                        })
                    except ValueError:
                        continue
        except (OSError, subprocess.TimeoutExpired):
            pass
    return gpus


def build_ports_map(*, top: int = DEFAULT_TOP_PROCS) -> dict[str, Any]:
    ports, src = list_listening_ports()
    procs = list_top_processes(top=top)
    gpus = probe_gpus()

    lines: list[str] = [f"Listening TCP ports ({len(ports)}, via {src}):"]
    if ports:
        for p in ports:
            proc_str = f"{p['process']} (pid {p['pid']})" if p["process"] and p["pid"] else (p["process"] or "-")
            lines.append(f"  {p['addr']}:{p['port']:<5d}  {proc_str}")
    else:
        lines.append("  (none detected)")

    lines.append(f"Top processes ({len(procs)}):")
    if procs:
        for r in procs:
            lines.append(
                f"  pid {r['pid']:<7d}  {r['cpu_pct']:5.1f}% CPU  {r['mem_pct']:4.1f}% MEM  {r['etime']:>11s}  {r['comm']}"
            )
    else:
        lines.append("  (none active)")

    if gpus:
        lines.append("GPUs:")
        for g in gpus:
            vram = ""
            if "vram_used_mb" in g and "vram_total_mb" in g:
                vram = f" | VRAM {g['vram_used_mb']}/{g['vram_total_mb']} MB"
            lines.append(f"  [{g['vendor']}] {g['name']}: {g['busy_pct']}% busy{vram}")
    else:
        lines.append("GPUs: none detected")

    return {
        "ports_source": src,
        "ports": ports,
        "processes": procs,
        "gpus": gpus,
        "text": "\n".join(lines) + "\n",
    }
