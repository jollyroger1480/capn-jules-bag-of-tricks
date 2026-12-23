"""Universal heavy-job & GPU flock mutex + CPU/IO/RAM guard (`bag guard`).

Prevents AI agents or background jobs from crashing a GPU or freezing a desktop
by launching two heavy compiles, renders, or local model runs at once:
  - Uses fcntl.flock() held in the parent across child lifetime (immune to Python 3
    PEP 446 O_CLOEXEC lock drops that break os.execvpe wrappers!)
  - Forwards SIGTERM/SIGINT to the child process group before releasing flock
  - Optional nice / ionice -c 3 politeness
  - Optional --min-free-mb RAM headroom check before launching
"""
from __future__ import annotations

import fcntl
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


def run_guarded(
    cmd: list[str],
    *,
    lock_name: str = "gpu_compute",
    lock_dir: Path | None = None,
    timeout_sec: float | None = None,
    nice_level: int | None = 15,
    idle_io: bool = True,
    min_free_mb: int = 0,
) -> int:
    """Execute cmd while holding an exclusive flock mutex and optional RAM/CPU/IO guards.

    Signal forwarding (SIGTERM/SIGINT to child process group) is active when called
    from the main thread.
    """
    if not cmd:
        raise ValueError("No command provided to bag guard")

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
            while True:
                try:
                    rc = proc.wait()
                    break
                except InterruptedError:
                    continue
        finally:
            if is_main:
                for sig, prev in old_handlers.items():
                    signal.signal(sig, prev)

        return (128 + abs(rc)) if rc < 0 else rc
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
