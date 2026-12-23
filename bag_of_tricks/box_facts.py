"""This machine in a few lines (`bag sys`): cores, load, RAM, swap, GPU, disks.

One call instead of `lscpu`, `uptime`, `free -h`, `nvidia-smi`, and `df -h`. It reads /proc
and /sys on Linux. Other systems show what the standard library can tell. For the other
machines on the network, use `bag fleet status`.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
from pathlib import Path
from typing import Any

from .ports_map import probe_gpus
from .safety import strip_control

PROC = Path("/proc")


def _read(name: str) -> str:
    try:
        return (PROC / name).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _cpu() -> dict[str, Any]:
    pairs = [ln.partition(":") for ln in _read("cpuinfo").splitlines()]
    model = next((v.strip() for k, _, v in pairs if k.strip() in ("model name", "Model")), "") or platform.machine()
    flags = next((v.split() for k, _, v in pairs if k.strip() == "flags"), [])
    socket, cores = "0", set()
    for key, _, value in pairs:
        if key.strip() == "physical id":
            socket = value.strip()
        elif key.strip() == "core id":
            cores.add((socket, value.strip()))
    threads = os.cpu_count() or 1
    return {
        "model": strip_control(" ".join(model.split())), "threads": threads, "cores": len(cores) or None,
        "simd": next((f for f in ("avx512f", "avx2", "avx", "sse4_2") if f in flags), None),
    }


def _memory() -> dict[str, int]:
    """Sizes in MB."""
    found = {}
    for ln in _read("meminfo").splitlines():
        key, _, value = ln.partition(":")
        number = value.split()[:1]
        if number and number[0].isdigit():
            found[key] = int(number[0]) // 1024
    if "MemTotal" not in found:
        return {}
    return {
        "ram_mb": found["MemTotal"], "ram_free_mb": found.get("MemAvailable", found.get("MemFree", 0)),
        "swap_mb": found.get("SwapTotal", 0), "swap_used_mb": found.get("SwapTotal", 0) - found.get("SwapFree", 0),
    }


def _disks() -> list[dict[str, Any]]:
    """Local block devices, each once. Network mounts are left out: a dead one would hang."""
    mounts: list[str] = []
    for ln in _read("mounts").splitlines():
        words = ln.split()
        if len(words) > 2 and words[0].startswith("/dev/") and words[2] not in ("squashfs", "iso9660"):
            mounts.append(words[1].replace("\\040", " "))
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    for mount in sorted(mounts or ["/"], key=lambda m: (len(m), m)):
        try:
            device = os.stat(mount).st_dev
            use = shutil.disk_usage(mount)
        except OSError:
            continue
        if device in seen or (use.total < 2_000_000_000 and mount != "/"):  # /boot/efi and the like
            continue
        seen.add(device)
        rows.append({
            "mount": strip_control(mount), "free_gb": round(use.free / 1e9, 1), "total_gb": round(use.total / 1e9, 1),
            "used_pct": round(100 * use.used / (use.used + use.free or 1)),
        })
    return rows


def box_facts() -> dict[str, Any]:
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        load = []
    up = _read("uptime").split()[:1]
    res: dict[str, Any] = {
        "host": strip_control(platform.node()), "os": strip_control(f"{platform.system()} {platform.release()}"),
        "cpu": _cpu(), "load": load, "uptime_h": round(float(up[0]) / 3600, 1) if up else None,
        "memory": _memory(), "gpus": probe_gpus(), "disks": _disks(),
    }
    cpu, mem = res["cpu"], res["memory"]
    cores = f"{cpu['cores']} cores / " if cpu["cores"] else ""
    lines = [
        f"{res['host']}: {res['os']}" + (f", up {res['uptime_h']:g} h" if up else ""),
        f"CPU   {cpu['model']}, {cores}{cpu['threads']} threads" + (f", {cpu['simd']}" if cpu["simd"] else ""),
    ]
    if load:
        lines.append(f"Load  {' '.join(f'{x:g}' for x in load)} ({round(100 * load[0] / cpu['threads'])}% of threads)")
    if mem:
        swap = f", swap {mem['swap_used_mb']:,} of {mem['swap_mb']:,} MB used" if mem["swap_mb"] else ", no swap"
        lines.append(f"RAM   {mem['ram_free_mb']:,} of {mem['ram_mb']:,} MB free{swap}")
    for g in res["gpus"]:
        vram = f", VRAM {g['vram_used_mb']:,} of {g['vram_total_mb']:,} MB used" if "vram_total_mb" in g else ""
        lines.append(f"GPU   [{g['vendor']}] {strip_control(g['name'])}: {g['busy_pct']}% busy{vram}")
    lines += [f"Disk  {d['mount']}: {d['free_gb']:g} of {d['total_gb']:g} GB free ({d['used_pct']}% used)" for d in res["disks"]]
    res["text"] = "".join(f"{ln}\n" for ln in lines)
    return res


def cli_args(p: Any) -> None:
    p.add_argument("--json", action="store_true")


def cli_run(args: Any) -> int:
    res = box_facts()
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "text"}, indent=2))
    else:
        print(res["text"], end="")
    return 0
