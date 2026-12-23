"""What a box is doing right now: the one probe behind both fleet-pick and fleet status dashboards.

Stdlib only and read-only. The callers send this file's source to a box over ssh (ssh_command), so it must
stay self-contained: no import of a neighbour, nothing that needs __file__.
"""
import base64
import os
import subprocess

FLOOR_LOCKS = ("/srv/bench-floor/.floor-referee.lock", "~/bench-floor/.floor-referee.lock")
DRAIN_UNIT = "bench-drain-referees.service"
FLOOR_UNITS = (DRAIN_UNIT, "bench-canary-referee.service")
TIMING_TOOLS = ("bench_floor", "bench-floor")
COMPILERS = {"cc1", "cc1plus", "rustc", "clang", "clang++", "lto1", "lto-wrapper", "ld", "ld.lld", "lld", "mold"}
DRIVERS = {"cargo", "make", "gmake", "ninja", "bazel"}
RUNNERS = {"pytest", "py.test", "pytest-3", "vitest", "vitest.mjs", "jest", "jest.js", "ctest", "cargo-nextest"}


def ssh_command(host, source, call, connect_sec=3, options=()):
    """argv that runs `source` and then prints `call` as JSON on the host."""
    payload = f"{source}\nimport json\nprint(json.dumps({call}))\n"
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    remote = "python3 -c \"import base64; exec(base64.b64decode('" + encoded + "'))\""
    return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_sec}", *options, host, remote]


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


# ---- load, memory, disk --------------------------------------------------------------------

def load_average():
    try:
        return list(os.getloadavg())
    except OSError:
        return None


def meminfo():
    """{name: kB} of /proc/meminfo."""
    rows = (line.split() for line in _read("/proc/meminfo").splitlines())
    return {row[0].rstrip(":"): int(row[1]) for row in rows if len(row) > 1}


def memory():
    info = meminfo()
    if not info:
        return {"error": "cannot read /proc/meminfo"}
    return {"available_kb": info.get("MemAvailable"), "total_kb": info.get("MemTotal")}


def disk_space(path):
    try:
        st = os.statvfs(path)
    except OSError as exc:
        return {"error": str(exc)}
    return {"free_kb": st.f_bavail * st.f_frsize // 1024, "total_kb": st.f_blocks * st.f_frsize // 1024}


def spinning(path):
    """True for a spinning disk, None when unknown (WSL)."""
    dev = os.stat(path).st_dev
    base = os.path.realpath(f"/sys/dev/block/{os.major(dev)}:{os.minor(dev)}")
    value = _read(base + "/queue/rotational") or _read(base + "/../queue/rotational")
    return value.strip() == "1" if value else None


# ---- processes -----------------------------------------------------------------------------

def process_table(proc="/proc"):
    """{pid: {"ppid", "state", "comm", "argv"}} of every process."""
    table = {}
    for name in os.listdir(proc):
        if name.isdigit():
            head, _, tail = _read(f"{proc}/{name}/stat").rpartition(")")
            fields = tail.split()
            if len(fields) > 1:
                argv = _read(f"{proc}/{name}/cmdline").rstrip("\0").split("\0")
                table[int(name)] = {"ppid": int(fields[1]), "state": fields[0], "comm": head.partition("(")[2],
                                    "argv": argv if argv != [""] else []}
    return table


def running_jobs(table):
    """(compilers and test runners alive, separate builds)."""
    live = {pid: p for pid, p in table.items() if p["state"] not in "ZTX"}
    compilers = sum(p["comm"] in COMPILERS for p in live.values())
    runners = sum(any(os.path.basename(a) in RUNNERS for a in p["argv"][:4]) for p in live.values())

    def under_driver(pid):
        while (pid := live[pid]["ppid"]) in live:
            if live[pid]["comm"] in DRIVERS:
                return True
        return False
    builds = sum(p["comm"] in DRIVERS and not under_driver(pid) for pid, p in live.items())
    return compilers + runners, max(builds, min(compilers, 1))


# ---- benchmark floor referees ---------------------------------------------------------------------

def referee_job(cmd, tools=TIMING_TOOLS):
    """What one process does for the referees, from its argv (2026-12-18).

    The primary loop (drain-referees.sh) runs ``bench-floor ... referee`` and, between
    referee passes, ``drain-pregates`` (pregate builds) and ``retry-submit``.
    ``python3 -m bench_floor.canary`` is the canary. Pass the argv list where there is one:
    in a joined string a word of a long argument looks like a subcommand.
    """
    tokens = cmd.split() if isinstance(cmd, str) else cmd
    if not tokens or not tokens[0].rsplit("/", 1)[-1].lower().startswith("python"):
        return None
    low = " ".join(tokens).lower()
    if any(tok.endswith(".canary") for tok in tokens):
        return {"mode": "canary", "project": "", "triage": False, "budget": None}
    if not any(t in low for t in tools):
        return None
    modes = {"referee": "referee", "drain-pregates": "pregate", "retry-submit": "submit-retry"}
    sub = next((tok for tok in tokens if tok in modes), "")
    if not sub:
        return None
    cfg_stem = ""
    budget = None
    for idx, tok in enumerate(tokens[:-1]):
        if tok == "--config":
            cfg_stem = tokens[idx + 1].rsplit("/", 1)[-1]
            cfg_stem = cfg_stem[:-5] if cfg_stem.endswith(".toml") else cfg_stem
        elif tok == "--budget":
            try:
                budget = float(tokens[idx + 1])
            except ValueError:
                budget = None
    triage = cfg_stem.endswith("-triage")
    project = cfg_stem[:-7] if triage else (cfg_stem or "unknown")
    mode = "triage" if (triage and sub == "referee") else modes[sub]
    return {"mode": mode, "project": project, "triage": triage, "budget": budget}


def referee_loops(table):
    """Pids of the primary drain loop (drain-referees.sh)."""
    return [pid for pid, p in table.items()
            if any(os.path.basename(a) == "drain-referees.sh" for a in p["argv"][:2])]


def unit_states(names):
    """{unit: active state} of the user units installed here; None when systemd cannot be asked."""
    try:
        text = subprocess.run(["systemctl", "--user", "show", "-p", "Id,LoadState,ActiveState", *names],
                              capture_output=True, text=True, timeout=5, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    shown = [dict(line.split("=", 1) for line in block.splitlines()) for block in text.strip().split("\n\n")]
    return {unit["Id"]: unit["ActiveState"] for unit in shown if unit["LoadState"] == "loaded"}


RESTARTS_LOOPING = 3
RESTART_WINDOW_SEC = 600


def restart_loops(names):
    """{unit: restart count} of the user units that systemd keeps restarting.

    A unit that crashes at start is "active" or "activating" on most looks, so its state alone hides
    it (2026-12-23: three managers, 60 restarts each). One that has run for a while has recovered."""
    try:
        text = subprocess.run(["systemctl", "--user", "show", "-p", "Id,NRestarts,ActiveEnterTimestampMonotonic", *names],
                              capture_output=True, text=True, timeout=5, check=True).stdout
        uptime = float(_read("/proc/uptime").split()[0])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {}
    return looping_units(text, uptime)


def looping_units(text, uptime):
    out = {}
    for block in text.strip().split("\n\n"):
        unit = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        count = int(unit.get("NRestarts") or 0)
        entered = int(unit.get("ActiveEnterTimestampMonotonic") or 0) / 1e6
        if count >= RESTARTS_LOOPING and uptime - entered < RESTART_WINDOW_SEC:
            out[unit["Id"]] = count
    return out


def held_lock(paths=FLOOR_LOCKS, locks=None):
    """The first of these files that is locked for timing. Reads /proc/locks, never takes the lock itself.

    A `fleet-pick run` job shares the lock (READ), which only keeps timing away."""
    rows = [line.split() for line in (_read("/proc/locks") if locks is None else locks).splitlines()]
    held = {row[5] for row in rows if "->" not in row and len(row) > 5 and row[3] == "WRITE"}
    for path in paths:
        try:
            st = os.stat(os.path.expanduser(path))
        except OSError:
            continue
        if f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}" in held:
            return path
    return None


def timing_session(table, units, lock, drain_unit=DRAIN_UNIT, tools=TIMING_TOOLS):
    """Why this box must be left alone for the perf floor's timing, or None.

    The one rule for who has room: fleet-pick, the floor's test placement (benchmark floor placement)
    and the dashboard all read it. A canary builds and times only under the lock, so one that
    waits takes no box (2026-12-23: its unit counted, and four idle boxes were refused at once).
    The primary loop counts always: it times almost without a gap.
    """
    if lock:
        return "referee lock held"
    if drain_unit and (units or {}).get(drain_unit) in ("active", "activating"):
        return f"{drain_unit} active"
    if referee_loops(table):
        return "drain-referees.sh running"
    modes = [job["mode"] for job in (referee_job(p["argv"], tools=tools) for p in table.values()) if job]
    return next((f"{mode} running" for mode in modes if mode in ("referee", "triage")), None)


def box_facts(locks=FLOOR_LOCKS, drain_unit=DRAIN_UNIT, floor_units=FLOOR_UNITS, tools=TIMING_TOOLS):
    """Everything fleet-pick needs to know about this box."""
    info, table, home = meminfo(), process_table(), os.path.expanduser("~")
    running, builds = running_jobs(table)
    units = tuple(floor_units) if floor_units else ((drain_unit,) if drain_unit else ())
    return {
        "load": load_average()[0], "cores": os.cpu_count(),
        "ram_gb": round(info["MemTotal"] / 1048576, 1),
        "ram_free_gb": round((memory()["available_kb"] or info["MemFree"]) / 1048576, 1),
        "swap_used_gb": round((info.get("SwapTotal", 0) - info.get("SwapFree", 0)) / 1048576, 1),
        "avx2": "avx2" in _read("/proc/cpuinfo").split(),
        "hdd": spinning(home), "disk_free_gb": round(disk_space(home)["free_kb"] / 1048576, 1),
        "running": running, "builds": builds,
        "timing": timing_session(table, unit_states(units), held_lock(locks), drain_unit=drain_unit, tools=tools),
    }
