"""Universal heavy-job & GPU flock mutex + CPU/IO/RAM/VRAM guard & progress watchdog (`bag guard`).

Prevents AI agents or background jobs from crashing a GPU or freezing a desktop
by launching two heavy compiles, renders, or local model runs at once:
  - Uses fcntl.flock() held in the parent across child lifetime (immune to Python 3
    PEP 446 O_CLOEXEC lock drops that break os.execvpe wrappers!)
  - Forwards SIGTERM/SIGINT to the child process group before releasing flock
  - Optional nice / ionice -c 3 politeness
  - Optional --min-free-mb RAM headroom check before launching
  - Optional --min-vram-mb discrete GPU VRAM floor + sysfs PCI bus-presence guard
  - Optional --require-probe JSON probe gate before GPU jobs may start
  - Optional --stall-timeout / --max-runtime watchdog that kills a job group when
    CPU/IO/output stops making progress or the GPU drops off the PCI bus
"""
from __future__ import annotations

import fcntl
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .config import get_cache_dir

PROBE_MAX_AGE_SEC = 7 * 86400


def _default_lock_dir() -> Path:
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        cand = Path(xdg) / "bag-locks"
        try:
            cand.mkdir(parents=True, exist_ok=True)
            if os.access(cand, os.W_OK | os.X_OK):
                return cand
        except OSError:
            pass
    fallback = get_cache_dir() / "locks"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _mem_avail_mb() -> int | None:
    """Return available RAM in MB on Linux via /proc/meminfo, or None on non-Linux hosts."""
    if platform.system() != "Linux":
        return None
    try:
        for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ln.startswith("MemAvailable:"):
                return int(ln.split()[1]) // 1024
    except OSError:
        pass
    return None


def card_on_bus(device_dir: Path) -> bool:
    """False when a PCI GPU has fallen off the bus (PCI config space reads 0xffffffff).

    Reads sysfs config bytes only; never opens /dev/dri/* so a wedged driver cannot
    trap this process in uninterruptible D state.
    """
    cfg = device_dir / "config"
    try:
        with open(cfg, "rb") as fh:
            head = fh.read(4)
        return head != b"\xff\xff\xff\xff"
    except OSError:
        return True


def vram_stats_mb(drm_root: Path | None = None) -> dict[str, Any]:
    """Discrete GPU VRAM snapshot in MB: {'found', 'lost', 'free_mb', 'total_mb'}."""
    root = Path("/sys/class/drm") if drm_root is None else Path(drm_root)
    found = False
    saw_lost = False
    best_free = 0
    best_total = 0

    if root.is_dir():
        for card in sorted(root.glob("card[0-9]*")):
            dev = card / "device"
            if not dev.is_dir():
                continue
            if not card_on_bus(dev):
                saw_lost = True
                continue
            v_tot = dev / "mem_info_vram_total"
            v_used = dev / "mem_info_vram_used"
            if not (v_tot.is_file() and v_used.is_file()):
                continue
            try:
                tot_b = int(v_tot.read_text(encoding="utf-8").strip())
                used_b = int(v_used.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                continue
            if tot_b <= 0:
                continue
            tot_mb = tot_b // (1024 * 1024)
            free_mb = max(0, (tot_b - used_b) // (1024 * 1024))
            if not found or (free_mb, tot_mb) > (best_free, best_total):
                found = True
                best_free = free_mb
                best_total = tot_mb

    if not found and not saw_lost and drm_root is None and shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if proc.returncode == 0:
                for ln in proc.stdout.splitlines():
                    cols = [c.strip() for c in ln.split(",")]
                    if len(cols) >= 2:
                        free_mb = max(0, int(float(cols[0])))
                        tot_mb = max(0, int(float(cols[1])))
                        if tot_mb > 0 and (not found or (free_mb, tot_mb) > (best_free, best_total)):
                            found = True
                            best_free = free_mb
                            best_total = tot_mb
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass

    return {
        "found": found,
        "lost": saw_lost and not found,
        "free_mb": best_free,
        "total_mb": best_total,
    }


def check_probe_file(
    probe_path: Path,
    *,
    max_age_sec: float = PROBE_MAX_AGE_SEC,
    now: float | None = None,
) -> tuple[bool, str]:
    """Verify a JSON GPU capability probe file ({'ok': true, 'at': epoch})."""
    path = Path(probe_path).expanduser()
    if not path.is_file():
        return False, f"GPU probe file missing ({path}); workload is disabled by default until a probe passes"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"unreadable GPU probe file ({path}): {exc}"
    if not isinstance(data, dict) or data.get("ok") is not True:
        reason = data.get("reason") if isinstance(data, dict) else None
        return False, f"GPU probe did not pass ({path})" + (f": {reason}" if reason else "")
    at = data.get("at")
    if isinstance(at, (int, float)) and max_age_sec > 0:
        age = (time.time() if now is None else now) - float(at)
        if age > max_age_sec:
            return False, f"GPU probe expired ({int(age // 86400)}d old): {path}"
    return True, "ok"


def wait_for_ram(min_free_mb: int, timeout_sec: float | None = None) -> bool:
    if min_free_mb <= 0:
        return True
    deadline = (time.monotonic() + timeout_sec) if timeout_sec is not None else None
    while True:
        avail = _mem_avail_mb()
        if avail is None or avail >= min_free_mb:
            return True
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(1.0, remaining))
        else:
            time.sleep(1.0)


def wait_for_vram(
    min_vram_mb: int,
    *,
    timeout_sec: float | None = None,
    drm_root: Path | None = None,
) -> tuple[bool, str]:
    """Ensure discrete GPU is on the PCI bus and has at least min_vram_mb free VRAM."""
    if min_vram_mb <= 0:
        return True, ""
    deadline = (time.monotonic() + timeout_sec) if timeout_sec is not None else None
    while True:
        st = vram_stats_mb(drm_root)
        if st["lost"]:
            return False, "GPU fallen off PCI bus (reboot required)"
        if not st["found"]:
            return False, f"no discrete GPU VRAM counter found (need {min_vram_mb} MB)"
        if st["total_mb"] < min_vram_mb:
            return False, f"GPU total VRAM {st['total_mb']} MB is below --min-vram-mb {min_vram_mb}"
        if st["free_mb"] >= min_vram_mb:
            return True, ""
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, f"timed out waiting for {min_vram_mb} MB free VRAM (have {st['free_mb']} MB)"
            time.sleep(min(1.0, remaining))
        else:
            time.sleep(1.0)


def _watch_signature(watch_path: Path | None) -> tuple[Any, ...]:
    if watch_path is None:
        return ()
    p = Path(watch_path).expanduser()
    try:
        if p.is_dir():
            count = 0
            newest = 0
            total = 0
            for idx, child in enumerate(p.iterdir()):
                if idx >= 256:
                    break
                try:
                    cst = child.stat()
                except OSError:
                    continue
                count += 1
                newest = max(newest, cst.st_mtime_ns)
                total += cst.st_size
            return (count, newest, total)
        if p.exists():
            st = p.stat()
            return (1, st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return (0, 0, 0)


def _pgrp_activity(pgid: int, proc_root: Path = Path("/proc")) -> tuple[int, int]:
    """Sum (cpu_ticks, io_bytes) across all live processes in process group pgid."""
    if not proc_root.is_dir():
        return (0, 0)
    cpu_ticks = 0
    io_bytes = 0
    try:
        names = os.listdir(proc_root)
    except OSError:
        return (0, 0)
    for name in names:
        if not name.isdigit():
            continue
        try:
            stat_txt = (proc_root / name / "stat").read_text(encoding="utf-8", errors="replace")
            fields = stat_txt.rpartition(")")[2].split()
            if len(fields) < 15 or fields[0] == "Z" or int(fields[2]) != pgid:
                continue
            cpu_ticks += int(fields[11]) + int(fields[12]) + int(fields[13]) + int(fields[14])
        except (OSError, ValueError):
            continue
        try:
            for ln in (proc_root / name / "io").read_text(encoding="utf-8", errors="replace").splitlines():
                k, _, v = ln.partition(":")
                if k in ("rchar", "wchar", "read_bytes", "write_bytes"):
                    io_bytes += int(v.strip())
        except (OSError, ValueError):
            pass
    return (cpu_ticks, io_bytes)


def _pgrp_has_live(pgid: int, proc_root: Path = Path("/proc")) -> bool:
    if not proc_root.is_dir():
        return False
    try:
        names = os.listdir(proc_root)
    except OSError:
        return False
    for name in names:
        if not name.isdigit():
            continue
        try:
            fields = (proc_root / name / "stat").read_text(encoding="utf-8", errors="replace").rpartition(")")[2].split()
            if len(fields) >= 3 and fields[0] != "Z" and int(fields[2]) == pgid:
                return True
        except (OSError, ValueError):
            continue
    return False


def _terminate_process_group(proc: subprocess.Popen[Any], grace_sec: float = 2.0) -> None:
    pgid = proc.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + max(0.05, grace_sec)
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _pgrp_has_live(pgid):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_guarded(
    cmd: list[str],
    *,
    lock_name: str = "gpu_compute",
    lock_dir: Path | None = None,
    timeout_sec: float | None = None,
    nice_level: int | None = 15,
    idle_io: bool = True,
    min_free_mb: int = 0,
    min_vram_mb: int = 0,
    stall_timeout_sec: float | None = None,
    max_runtime_sec: float | None = None,
    watch_path: Path | None = None,
    require_probe: Path | None = None,
    drm_root: Path | None = None,
    kill_grace_sec: float = 2.0,
) -> int:
    """Execute cmd while holding an exclusive flock mutex and optional RAM/VRAM/probe/watchdog guards.

    Signal forwarding (SIGTERM/SIGINT to child process group) is active when called
    from the main thread.
    """
    if not cmd:
        raise ValueError("No command provided to bag guard")

    if require_probe is not None:
        ok_probe, why_probe = check_probe_file(require_probe)
        if not ok_probe:
            print(f"bag guard: {why_probe}", file=sys.stderr)
            return 126

    # Fast pre-lock fail when GPU is already off the PCI bus
    check_bus = min_vram_mb > 0 or lock_name.lower().startswith("gpu")
    if check_bus and vram_stats_mb(drm_root)["lost"]:
        print("bag guard: GPU fallen off PCI bus (reboot required)", file=sys.stderr)
        return 125

    if lock_dir is not None:
        base = Path(lock_dir)
        base.mkdir(parents=True, exist_ok=True)
    else:
        base = _default_lock_dir()

    safe_name = "".join(c if c.isalnum() or c in "-_." else "_" for c in lock_name)
    lock_path = base / f"{safe_name}.lock"

    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    deadline = (time.monotonic() + timeout_sec) if timeout_sec is not None else None
    acquired = False
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        print(f"bag guard: timed out waiting for lock {lock_path}", file=sys.stderr)
                        return 124
                    time.sleep(min(0.2, remaining))
                else:
                    time.sleep(0.2)

        if min_free_mb > 0:
            remaining_ram = max(0.0, deadline - time.monotonic()) if deadline is not None else None
            if not wait_for_ram(min_free_mb, timeout_sec=remaining_ram):
                print(f"bag guard: timed out waiting for {min_free_mb} MB free RAM", file=sys.stderr)
                return 125

        if min_vram_mb > 0:
            remaining_vram = max(0.0, deadline - time.monotonic()) if deadline is not None else None
            ok_vram, why_vram = wait_for_vram(min_vram_mb, timeout_sec=remaining_vram, drm_root=drm_root)
            if not ok_vram:
                print(f"bag guard: {why_vram}", file=sys.stderr)
                return 125
        elif check_bus and vram_stats_mb(drm_root)["lost"]:
            print("bag guard: GPU fallen off PCI bus (reboot required)", file=sys.stderr)
            return 125

        had_gpu_at_start = check_bus and vram_stats_mb(drm_root)["found"]

        exec_cmd = list(cmd)
        if idle_io and shutil.which("ionice"):
            exec_cmd = ["ionice", "-c", "3"] + exec_cmd
        if nice_level is not None and shutil.which("nice"):
            exec_cmd = ["nice", "-n", str(int(nice_level))] + exec_cmd

        # Hold flock in parent across child process group lifetime (never os.execvpe!)
        is_main = threading.current_thread() is threading.main_thread()
        old_handlers: dict[int, Any] = {}
        proc_ref: list[subprocess.Popen[Any] | None] = [None]
        pending_sigs: list[int] = []

        def _forward(signum: int, _frame: Any) -> None:
            p = proc_ref[0]
            if p is not None:
                try:
                    os.killpg(p.pid, signum)
                except ProcessLookupError:
                    pass
            else:
                pending_sigs.append(signum)

        use_watchdog = (
            (stall_timeout_sec is not None and stall_timeout_sec > 0)
            or (max_runtime_sec is not None and max_runtime_sec > 0)
            or had_gpu_at_start
        )

        try:
            if is_main:
                for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                    old_handlers[sig] = signal.getsignal(sig)
                    signal.signal(sig, _forward)
            # The child inherits the lock fd: if this wrapper is killed outright, the job
            # still holds the lock until it ends, so a second heavy job cannot start beside it.
            proc = subprocess.Popen(exec_cmd, start_new_session=True, pass_fds=(fd,))
            proc_ref[0] = proc
            for sig in pending_sigs:
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    pass

            if not use_watchdog:
                while True:
                    try:
                        rc = proc.wait()
                        break
                    except InterruptedError:
                        continue
            else:
                started = time.monotonic()
                last_prog = started
                last_tok = (_pgrp_activity(proc.pid), _watch_signature(watch_path))
                candidates = [0.25]
                if stall_timeout_sec is not None and stall_timeout_sec > 0:
                    candidates.append(max(0.05, stall_timeout_sec / 4.0))
                if max_runtime_sec is not None and max_runtime_sec > 0:
                    candidates.append(max(0.05, max_runtime_sec / 4.0))
                poll_sec = min(candidates)
                killed_rc: int | None = None

                while True:
                    polled = proc.poll()
                    if polled is not None:
                        rc = polled
                        break
                    now = time.monotonic()
                    if had_gpu_at_start and vram_stats_mb(drm_root)["lost"]:
                        print("bag guard: GPU dropped off PCI bus during job; terminating", file=sys.stderr)
                        _terminate_process_group(proc, grace_sec=0.2)
                        killed_rc = 125
                        break
                    if max_runtime_sec is not None and max_runtime_sec > 0 and (now - started) >= max_runtime_sec:
                        print(
                            f"bag guard: watchdog killed job after max runtime {max_runtime_sec:g}s",
                            file=sys.stderr,
                        )
                        _terminate_process_group(proc, grace_sec=min(kill_grace_sec, max(0.1, max_runtime_sec)))
                        killed_rc = 124
                        break
                    if stall_timeout_sec is not None and stall_timeout_sec > 0:
                        tok = (_pgrp_activity(proc.pid), _watch_signature(watch_path))
                        if tok != last_tok:
                            last_tok = tok
                            last_prog = now
                        elif (now - last_prog) >= stall_timeout_sec:
                            print(
                                f"bag guard: watchdog killed job after {stall_timeout_sec:g}s without progress",
                                file=sys.stderr,
                            )
                            _terminate_process_group(proc, grace_sec=min(kill_grace_sec, max(0.1, stall_timeout_sec)))
                            killed_rc = 124
                            break
                    time.sleep(poll_sec)

                if killed_rc is not None:
                    while True:
                        try:
                            proc.wait(timeout=5)
                            break
                        except subprocess.TimeoutExpired:
                            break
                        except InterruptedError:
                            continue
                    return killed_rc
        finally:
            if is_main:
                for sig, prev in old_handlers.items():
                    signal.signal(sig, prev)

        return (128 + abs(rc)) if rc < 0 else rc
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
