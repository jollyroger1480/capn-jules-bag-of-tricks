#!/usr/bin/env python3
"""fleet-pick: pick the best, least busy box of the fleet for a job, and run the job there.

  fleet-pick [--kind test|build|bench-prep|light]     print the picked box (the reason goes to stderr)
  fleet-pick --all                                    ranked table of every box; reserves nothing
  fleet-pick run [options] [--sync DIR] -- CMD...     run CMD there and return its exit code

Options: --need avx2|gpu|ram=GB|cores=N (repeat or comma list)  --exclude BOX,...  --json  --config FILE

run copies DIR (without .git, target, node_modules, build dirs, secrets) to ~/fleet-pick-jobs/<id>/<DIR name>/
on the box, runs CMD in it with nice -n 10, streams the output, and always deletes the copy. Without --sync
CMD starts in an empty dir. Nothing is copied back. A job on this box runs the same way, without ssh.
A pick holds its box for a minute, a run until it ends, so callers on this machine spread out. A run also
shares the box's benchmark floor lock, from before the copy until every process it started has ended: no timing
session starts there before that.

Exit code: CMD's own; 125 when fleet-pick itself failed or no box fits; 75 when every box
that fits is full or timing right now, so wait and ask again. Policy: fleet-pick.toml.
The probe is box_probe.py, shared with fleet status dashboards.
"""
from __future__ import annotations

import argparse
import fcntl
import inspect
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import box_probe
import runner

HERE = Path(__file__).resolve().parent
FAILED = 125
FULL = 75  # EX_TEMPFAIL: no box has a free thread now, ask again later
ALIVE = ["-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3"]
PROBE_SOURCE = inspect.getsource(box_probe)


class PickError(Exception):
    code = FAILED


class NoRoom(PickError):
    code = FULL


class Stopped(BaseException):
    def __init__(self, signum: int):
        self.signum = signum


def note(text: str) -> None:
    print(f"fleet-pick: {text}", file=sys.stderr, flush=True)


# ---- config --------------------------------------------------------------------------------

def default_config_path() -> Path:
    own = HERE / "fleet-pick.toml"
    return own if own.exists() else HERE / "fleet-pick.example.toml"


def load_config(path: str | Path | None = None) -> dict:
    """The policy file, with [box.*] optionally filled up from a manifest's host list."""
    cfg_file = Path(path) if path else default_config_path()
    cfg = tomllib.loads(cfg_file.read_text())
    hosts = {}
    if cfg.get("manifest"):
        mpath = Path(cfg["manifest"]).expanduser()
        if not mpath.is_absolute():
            mpath = (cfg_file.parent / mpath).resolve()
        hosts = tomllib.loads(mpath.read_text())["hosts"]
    own = cfg.get("box", {})
    default_box = cfg.get("box_default", {})
    boxes = {name: {**host, **own.get(name, default_box)} for name, host in hosts.items() if name != "new"}
    boxes.update({name: {**default_box, **box} for name, box in own.items() if name not in boxes})
    for name, box in boxes.items():
        if "hostname" not in box:
            raise PickError(f"box {name} is not in the manifest and has no hostname")
        box.setdefault("ssh", name)
    return {**cfg, "box": boxes}


def local_box(cfg: dict, hostname: str | None = None) -> str | None:
    hostname = hostname or socket.gethostname()
    return next((n for n, b in cfg["box"].items() if b["hostname"].lower() == hostname.lower()), None)


def parse_needs(values: list[str]) -> dict:
    needs: dict = {}
    for item in ",".join(values).split(","):
        key, _, value = item.strip().partition("=")
        if key in ("avx2", "gpu", "gpu-image", "gpu_image") and not value:
            needs["gpu_image" if key.startswith("gpu") and "image" in key else key] = True
        elif key in ("ram", "cores", "vram"):
            try:
                needs[key] = float(value)
            except ValueError:
                raise PickError(f"--need {key} wants a number, got {value!r}") from None
        elif item:
            raise PickError(f"unknown need {item!r}: avx2, gpu, gpu-image, vram=GB, ram=GB or cores=N")
    return needs


# ---- probe ---------------------------------------------------------------------------------

def _timing_kwargs(cfg: dict) -> dict:
    t = cfg.get("timing") or {}
    kw = {}
    if "locks" in t:
        kw["locks"] = tuple(t["locks"])
    if "drain_unit" in t:
        kw["drain_unit"] = str(t["drain_unit"])
    if "floor_units" in t:
        kw["floor_units"] = tuple(t["floor_units"])
    if "tools" in t:
        kw["tools"] = tuple(t["tools"])
    return kw


def probe_box(cfg: dict, name: str, local: bool) -> dict:
    """Facts about one box, or {"error": why}. Never raises: a box that is off is normal."""
    limits = cfg["probe"]
    tkw = _timing_kwargs(cfg)
    call = f"box_facts(**{tkw!r})" if tkw else "box_facts()"
    try:
        if local:
            return box_probe.box_facts(**tkw)
        run = subprocess.run(box_probe.ssh_command(cfg["box"][name]["ssh"], PROBE_SOURCE, call,
                                                   limits["connect_sec"]),
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=limits["total_sec"])
        if run.returncode:
            return {"error": (run.stderr.strip().splitlines() or [f"exit {run.returncode}"])[-1][:120]}
        return json.loads(run.stdout.strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return {"error": f"no answer in {limits['total_sec']} s"}
    except (OSError, ValueError, LookupError) as exc:
        return {"error": f"bad answer: {exc}"}


def probe_all(cfg: dict, names: list[str], here: str | None) -> dict[str, dict]:
    if not names:
        return {}
    with ThreadPoolExecutor(len(names)) as pool:
        return dict(zip(names, pool.map(lambda n: probe_box(cfg, n, n == here), names)))


# ---- reservations --------------------------------------------------------------------------

def proc_start(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return None


class Reservations:
    """One small file per held box on this machine: <box>.<id>.json. Use inside `with`: it takes the lock."""

    def __init__(self, folder: Path | None = None, now=time.time):
        self.folder = folder or Path(os.environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "fleet-pick"
        self.now = now

    def __enter__(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.folder / ".lock", "a")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        return self

    def __exit__(self, *_):
        self.handle.close()

    def active(self) -> list[dict]:
        """Live ones; expired files and files of dead runs are removed."""
        found = []
        for path in self.folder.glob("*.json"):
            try:
                item = json.loads(path.read_text())
                live = proc_start(item["pid"]) == item["start"] if item.get("pid") else item["until"] > self.now()
            except (OSError, ValueError, KeyError):
                live = False
            if live:
                found.append({**item, "age": self.now() - item["at"]})
            else:
                path.unlink(missing_ok=True)
        return found

    def add(self, box: str, kind: str, spec: dict, hold_sec: float | None) -> Path:
        """hold_sec None: held until this process ends or releases it."""
        item = {"box": box, "kind": kind, "cores": spec["cores"], "ram_gb": spec["ram_gb"],
                "build": bool(spec.get("build")), "at": self.now()}
        if hold_sec is None:
            item.update(pid=os.getpid(), start=proc_start(os.getpid()))
        else:
            item["until"] = self.now() + hold_sec
        path = self.folder / f"{box}.{os.getpid()}-{time.time_ns()}.json"
        path.write_text(json.dumps(item))
        return path


# ---- score ---------------------------------------------------------------------------------

def job_spec(cfg: dict, kind: str, needs: dict) -> dict:
    """The kind's expected use, raised to what --need asks for."""
    spec = cfg["kind"][kind]
    return {**spec, "ram_gb": max(spec["ram_gb"], needs.get("ram", 0)),
            "cores": max(spec["cores"], needs.get("cores", 0)),
            "min_vram_gb": max(float(spec.get("min_vram_gb") or 0), needs.get("vram", 0))}


def judge(cfg: dict, name: str, facts: dict, kind: str, needs: dict, held: list[dict], sync: bool = False) -> dict:
    """{box, score, reason} for a box that fits, {box, score: None, reason: why not} otherwise."""
    box, spec = cfg["box"][name], job_spec(cfg, kind, needs)

    def no(why: str) -> dict:
        return {"box": name, "score": None, "reason": why, "facts": facts}
    if "error" in facts:
        return no(f"skipped: {facts['error']}")
    if facts["timing"]:
        return no(f"timing session: {facts['timing']}")
    if kind in box.get("never", {}):
        return no(f"never takes {kind}: {box['never'][kind]}")
    held = [h for h in held if h["box"] == name]
    fresh = [h for h in held if h["age"] < cfg["reserve"]["fresh_sec"]]  # not visible in the load yet
    old = [h for h in held if h not in fresh]
    if spec.get("build"):
        cap = box["max_builds"]
        if not cap:
            return no("never takes builds")
        builds = max(facts["builds"], sum(h["build"] for h in old)) + sum(h["build"] for h in fresh)
        if builds >= cap:
            return no(f"{builds} build(s) running, cap {cap}")
    if needs.get("avx2") and not facts["avx2"]:
        return no("no AVX2")
    if needs.get("gpu") and not box.get("gpu"):
        return no("no GPU for jobs")
    if spec.get("need_gpu_image") or needs.get("gpu_image"):
        if not box.get("gpu_image", False):
            probe_raw = box.get("gpu_image_probe")
            probe_ok = False
            if probe_raw:
                pp = Path(probe_raw).expanduser()
                try:
                    pdata = json.loads(pp.read_text())
                    probe_ok = isinstance(pdata, dict) and pdata.get("ok") is True and (
                        not isinstance(pdata.get("at"), (int, float)) or (time.time() - float(pdata["at"])) <= 7 * 86400
                    )
                except (OSError, ValueError):
                    probe_ok = False
            if not probe_ok:
                return no("gpu_image disabled until probe passes")
    need_vram = max(float(spec.get("min_vram_gb") or 0), float(needs.get("vram") or 0))
    if need_vram > 0:
        box_vram = box.get("gpu_vram_gb")
        if box_vram is None or float(box_vram) < need_vram:
            return no(f"VRAM {box_vram or 0} GB < {need_vram:g} GB")
    if facts["cores"] < needs.get("cores", 0):
        return no(f"{facts['cores']} cores, need {needs['cores']:g}")
    ram = facts["ram_free_gb"] - sum(h["ram_gb"] for h in fresh)
    if ram < spec["ram_gb"]:
        return no(f"{ram:.1f} GB RAM free, need {spec['ram_gb']:g}")
    if facts["disk_free_gb"] < spec["disk_gb"]:
        return no(f"{facts['disk_free_gb']} GB disk free, need {spec['disk_gb']}")
    # the load average lags a minute, so what is running now counts too
    used = max(facts["load"], facts["running"], sum(h["cores"] for h in old)) + sum(h["cores"] for h in fresh)
    if spec.get("ceiling") and used >= box.get("load_ceiling", float("inf")):
        return no(f"load {used:.1f}, ceiling {box['load_ceiling']}")

    free = max(0.0, facts["cores"] - used)
    why = [f"{free:.1f} of {facts['cores']} threads free", f"{ram:.0f} GB RAM free"]
    score = free * box["speed"] * box.get("share", 1.0) * min(1.0, ram / (2 * spec["ram_gb"]))
    if facts["swap_used_gb"] >= 0.1:
        score *= max(0.5, 1 - 2 * facts["swap_used_gb"] / facts["ram_gb"])
        why.append(f"{facts['swap_used_gb']} GB swap used")
    if facts["hdd"]:
        score *= spec["hdd"]
        why.append("spinning disk")
    if box.get("slow_link") and (sync or spec.get("moves_files")):
        score *= spec["slow_link"]
        why.append("slow link")
    if held:
        why.append(f"{len(held)} reserved")
    return {"box": name, "score": round(score, 2), "reason": ", ".join(why), "facts": facts,
            "crowding": used / facts["cores"]}


def rank(cfg: dict, probes: dict, kind: str, needs: dict, held: list[dict], sync: bool = False) -> list[dict]:
    """Best first, full boxes (score 0) by crowding after them, boxes that do not fit last."""
    rows = [judge(cfg, n, f, kind, needs, held, sync) for n, f in probes.items()]
    return sorted(rows, key=lambda r: (r["score"] is None, -(r["score"] or 0), r.get("crowding", 0)))


def choose(cfg: dict, probes: dict, kind: str, needs: dict, res: Reservations, hold_sec: float | None,
           sync: bool = False) -> tuple[dict, Path]:
    """Pick and reserve in one locked step. NoRoom when every box that fits is full."""
    with res:
        rows = rank(cfg, probes, kind, needs, res.active(), sync)
        if not rows or not rows[0]["score"]:
            why = "; ".join(f"{r['box']}: {r['reason']}" for r in rows) or "all excluded"
            if any(r["score"] == 0 or r["facts"].get("timing") for r in rows):
                raise NoRoom(f"no box has room: {why}")
            raise PickError(f"no box fits: {why}")
        return rows[0], res.add(rows[0]["box"], kind, job_spec(cfg, kind, needs), hold_sec)


# ---- run -----------------------------------------------------------------------------------

def run_job(cfg: dict, name: str, local: bool, cmd: list[str], sync: str | None) -> int:
    job = {"id": f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}", "sub": "", "cmd": cmd}
    if "floor_dirs" in (cfg.get("timing") or {}):
        job["floor_dirs"] = list(cfg["timing"]["floor_dirs"])
    scratch = f"fleet-pick-jobs/{job['id']}"
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={cfg['probe']['connect_sec']}", *ALIVE]

    def on_box(argv: list[str]) -> list[str]:
        return argv if local else [*ssh, cfg["box"][name]["ssh"], shlex.join(argv)]
    caught = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

    def stopped(signum, _):
        raise Stopped(signum)
    before = {s: signal.signal(s, stopped) for s in caught}
    proc = None
    try:
        source = Path(sync).resolve() if sync else None
        job["sub"] = source.name if source else ""  # keeps the dir name, so a package still imports by its own name
        proc = subprocess.Popen(on_box(["python3", "-c", (HERE / "runner.py").read_text(), json.dumps(job)]), bufsize=0,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE if source else None, start_new_session=True)
        if source and wait_ready(proc):  # it has the box lock now, so no timing runs beside the copy
            dest = f"{Path.home()}/{scratch}" if local else f"{cfg['box'][name]['ssh']}:{scratch}"
            opts = [f"--exclude={x}" for x in cfg["sync"]["exclude"]]
            # setpriv: a copy never goes on after this process, not even when it is killed
            copied = subprocess.run(["setpriv", "--pdeathsig", "KILL", "rsync", "-a", "--chmod=u+rwX", "--mkpath",
                                     "-e", shlex.join(ssh), *opts, f"{source}/", f"{dest}/{source.name}/"],
                                    start_new_session=True)
            if copied.returncode:
                raise PickError(f"copy to {name} failed (rsync exit {copied.returncode})")
            output = threading.Thread(target=pass_on, args=(proc.stdout,), daemon=True)
            output.start()
            try:
                proc.stdin.write(runner.GO)
            except BrokenPipeError:
                pass  # the runner is gone; its exit code says why
            output.join()
        rc = proc.wait()
        if rc == 255 and not local:
            note(f"exit 255 is either the command's own or a lost ssh connection to {name}")
        return rc if rc >= 0 else 128 - rc
    except Stopped as exc:
        note(f"stopped by signal {exc.signum}; ending the job on {name}")
        return 128 + exc.signum
    finally:
        for s in caught:
            signal.signal(s, signal.SIG_IGN)
        if proc:
            proc.stdin.close()  # tells the runner to end the job and clean up
            try:
                proc.wait(20)
            except subprocess.TimeoutExpired:
                proc.kill()
        remove_scratch(name, scratch, on_box)
        for s, handler in before.items():
            signal.signal(s, handler)


def wait_ready(proc: subprocess.Popen) -> bool:
    """True once the runner holds the box lock, False when it ended instead."""
    for line in iter(proc.stdout.readline, b""):
        if line.strip() == runner.READY.encode():
            return True
        os.write(1, line)  # a login script's greeting
    return False


def pass_on(source) -> None:
    """The job's output to ours, as it comes. When ours is closed the job's closes too."""
    with source:
        try:
            while data := os.read(source.fileno(), 65536):
                while data:
                    data = data[os.write(1, data):]
        except BrokenPipeError:
            pass


def remove_scratch(name: str, scratch: str, on_box) -> bool:
    """The runner deletes it; this proves it, and covers a runner that never started or was killed."""
    script = f"cd && rm -rf -- {scratch}; rmdir fleet-pick-jobs 2>/dev/null; [ ! -e {scratch} ]"
    try:
        gone = subprocess.run(on_box(["sh", "-c", script]), timeout=60, stdin=subprocess.DEVNULL).returncode == 0
    except subprocess.TimeoutExpired:
        gone = False
    note(f"scratch removed on {name}" if gone else f"scratch NOT removed: {name}:~/{scratch}")
    return gone


# ---- command line --------------------------------------------------------------------------

def table(rows: list[dict]) -> str:
    lines = [f"{'BOX':<11}{'SCORE':>6}{'LOAD':>7}{'THR':>5}{'RAM FREE':>10}{'SWAP':>6}{'DISK':>6}{'JOBS':>6}  REASON"]
    for r in rows:
        f, score = r["facts"], "-" if r["score"] is None else f"{r['score']:.2f}"
        if "error" in f:
            cells = "".join(f"{'-':>{w}}" for w in (7, 5, 10, 6, 6, 6))
        else:
            disk = {True: "hdd", False: "ssd", None: "?"}[f["hdd"]]
            cells = (f"{f['load']:>7.2f}{f['cores']:>5}{f['ram_free_gb']:>10.1f}{f['swap_used_gb']:>6.1f}"
                     f"{disk:>6}{f['running']:>6}")
        lines.append(f"{r['box']:<11}{score:>6}{cells}  {r['reason']}")
    return "\n".join(lines)


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    running = argv[:1] == ["run"]
    cmd: list[str] = []
    if running:
        argv = argv[1:]
        if "--" in argv:
            cut = argv.index("--")
            argv, cmd = argv[:cut], argv[cut + 1:]
    parser = argparse.ArgumentParser(prog="fleet-pick", description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kind", default="test", choices=["test", "build", "bench-prep", "light", "gpu-image"])
    parser.add_argument("--need", action="append", default=[], metavar="WHAT")
    parser.add_argument("--exclude", action="append", default=[], metavar="BOX")
    parser.add_argument("--config", help=argparse.SUPPRESS)
    if running:
        parser.add_argument("--sync", metavar="DIR")
    else:
        parser.add_argument("--all", action="store_true")
        parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    args.run = running
    if running and not cmd:
        parser.error("run needs a command after --")
    if running and args.sync and not Path(args.sync).is_dir():
        parser.error(f"--sync: no such dir: {args.sync}")
    return args, cmd


def main(argv: list[str] | None = None) -> int:
    args, cmd = parse_args(sys.argv[1:] if argv is None else argv)
    lease = None
    try:
        cfg = load_config(args.config)
        needs = parse_needs(args.need)
        excluded = {x.strip() for x in ",".join(args.exclude).split(",") if x.strip()}
        if unknown := excluded - set(cfg["box"]):
            raise PickError(f"unknown box {', '.join(sorted(unknown))}; boxes: {', '.join(cfg['box'])}")
        here = local_box(cfg)
        probes = probe_all(cfg, [n for n in cfg["box"] if n not in excluded], here)
        res = Reservations()
        if not args.run and args.all:
            with res:
                rows = rank(cfg, probes, args.kind, needs, res.active())
            print(json.dumps(rows) if args.json else table(rows))
            return 0
        for name, facts in probes.items():
            if "error" in facts:
                note(f"{name} skipped: {facts['error']}")
        sync = args.run and bool(args.sync)
        best, lease = choose(cfg, probes, args.kind, needs, res, None if args.run else cfg["reserve"]["fresh_sec"], sync)
        name = best["box"]
        if not args.run:
            lease = None  # expires by itself
            if args.json:
                print(json.dumps({**best, "ssh": None if name == here else cfg["box"][name]["ssh"]}))
            else:
                print(name, flush=True)
                note(f"{name}: {best['reason']} (score {best['score']})")
            return 0
        note(f"running on {name}{' (this box)' if name == here else ''}: {best['reason']} (score {best['score']})")
        began = time.monotonic()
        rc = run_job(cfg, name, name == here, cmd, args.sync)
        note(f"ran on {name}, exit {rc}, {time.monotonic() - began:.1f} s")
        return rc
    except PickError as exc:
        note(str(exc))
        return exc.code
    finally:
        if lease:
            lease.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
