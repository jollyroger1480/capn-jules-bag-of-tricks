"""Tests for fleet-pick and the shared box probe. Fake probe data; the run tests use this box only, never ssh."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent / "fleet" / "fleet-pick"
sys.path.insert(0, str(HERE))
import box_probe  # noqa: E402
import fleet_pick as fp  # noqa: E402
import runner  # noqa: E402

BOXES = ("hub", "studio", "worker-mini", "builder-a", "builder-b")
SIZES = {"hub": (16, 31, False, True), "studio": (4, 31, False, True), "worker-mini": (4, 14, False, False),
         "builder-a": (8, 23, True, True), "builder-b": (8, 11, True, False), "road-laptop": (4, 16, None, True)}


@pytest.fixture
def cfg(tmp_path):
    """The real policy with a fixed host list, so the test runs on a box without the manifest too."""
    manifest = tmp_path / "manifest.toml"
    manifest.write_text("".join(f'[hosts.{b}]\nhostname = "{b}-pc"\n' for b in BOXES) + '[hosts.new]\nx = 1\n')
    text = (HERE / "fleet-pick.example.toml").read_text()
    policy = tmp_path / "fleet-pick.toml"
    policy.write_text(text.replace('manifest = "manifest.example.toml"', f'manifest = "{manifest}"'))
    return fp.load_config(policy)


@pytest.fixture
def res(tmp_path):
    return fp.Reservations(tmp_path / "held")


def facts(name, **changes):
    cores, ram, hdd, avx2 = SIZES[name]
    return {"load": 0.0, "cores": cores, "ram_gb": ram, "ram_free_gb": ram - 3, "swap_used_gb": 0, "avx2": avx2,
            "hdd": hdd, "disk_free_gb": 100, "running": 0, "builds": 0, "timing": None, **changes}


def fleet(**changes):
    return {name: facts(name, **changes.get(name.replace("-", "_"), {})) for name in SIZES}


def judged(cfg, name, kind="test", needs=None, held=(), sync=False, **changes):
    return fp.judge(cfg, name, facts(name, **changes), kind, needs or {}, list(held), sync)


def held(box, kind="test", age=0, cores=2, ram=2):
    return {"box": box, "kind": kind, "cores": cores, "ram_gb": ram, "build": kind == "build", "age": age}


# ---- hard rules ----

@pytest.mark.parametrize("kind", ["test", "build", "bench-prep", "light"])
def test_box_in_timing_session_is_never_picked(cfg, kind):
    for name in SIZES:
        row = judged(cfg, name, kind, timing="triage running")
        assert row["score"] is None and "timing" in row["reason"]


@pytest.mark.parametrize("name", ["hub", "road-laptop"])
@pytest.mark.parametrize("kind", ["build", "bench-prep"])
def test_hub_and_laptop_never_take_builds(cfg, name, kind):
    assert judged(cfg, name, kind)["reason"] == "never takes builds"


def test_hub_never_takes_test_suites_and_takes_light_jobs(cfg):
    assert judged(cfg, "hub", load=0.5)["score"] is None
    assert judged(cfg, "hub", load=0.5)["reason"].startswith("never takes test")
    assert judged(cfg, "hub", "light", load=4.5)["score"] > 0


def test_owner_numbers_are_in_the_config(cfg):
    got = {n: (b["max_builds"], b.get("load_ceiling")) for n, b in cfg["box"].items()}
    assert got == {"hub": (0, 4.5), "studio": (2, 6.0), "worker-mini": (1, None), "builder-a": (1, 7.2), "builder-b": (1, 6.5),
                   "road-laptop": (0, None)}


def test_build_cap_counts_running_and_reserved_builds(cfg):
    assert judged(cfg, "studio", "build", builds=1)["score"] > 0
    assert judged(cfg, "studio", "build", builds=2)["score"] is None
    assert judged(cfg, "studio", "build", builds=1, held=[held("studio", "build")])["score"] is None


def test_running_build_we_reserved_is_not_counted_twice(cfg):
    ours = held("studio", "build", age=300, cores=1)
    assert judged(cfg, "studio", "build", builds=1, held=[ours])["score"] > 0


def test_box_without_avx2_is_out_only_when_needed(cfg):
    assert judged(cfg, "builder-b", needs={"avx2": True})["score"] is None
    assert judged(cfg, "builder-b")["score"] > 0


def test_gpu_jobs_never_go_to_worker_mini(cfg):
    rows = fp.rank(cfg, fleet(), "light", {"gpu": True}, [])
    assert {r["box"] for r in rows if r["score"] is not None} == {"hub", "studio"}


def test_ram_and_cores_needs_are_hard(cfg):
    assert judged(cfg, "builder-b", needs={"ram": 9.0})["score"] is None
    assert judged(cfg, "studio", needs={"cores": 6.0})["score"] is None
    assert judged(cfg, "builder-a", needs={"cores": 6.0, "ram": 9.0})["score"] > 0


def test_box_short_of_ram_or_disk_is_not_picked(cfg):
    assert judged(cfg, "studio", ram_free_gb=1.5)["score"] is None
    assert judged(cfg, "studio", "build", disk_free_gb=5)["score"] is None


def test_unreachable_box_is_skipped(cfg, res):
    probes = {**fleet(), "studio": {"error": "no answer"}}
    best, _ = fp.choose(cfg, probes, "test", {}, res, 60)
    assert best["box"] != "studio"
    assert fp.rank(cfg, probes, "test", {}, [])[-1]["score"] is None


def test_probe_failure_is_a_fact_not_an_exception(cfg, monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("ssh", 1)
    monkeypatch.setattr(fp.subprocess, "run", slow)
    assert "no answer" in fp.probe_box(cfg, "studio", False)["error"]
    monkeypatch.setattr(fp.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 255, "", "x\nno route"))
    assert fp.probe_box(cfg, "studio", False) == {"error": "no route"}
    monkeypatch.setattr(fp.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
    assert "bad answer" in fp.probe_box(cfg, "studio", False)["error"]


def test_no_fitting_box_names_every_reason(cfg, res):
    with pytest.raises(fp.NoRoom, match="studio: timing.*"):  # frees by itself: wait
        fp.choose(cfg, {n: facts(n, timing="x") for n in SIZES}, "test", {}, res, 60)
    with pytest.raises(fp.PickError, match="no box fits: studio: skipped: no answer") as caught:
        fp.choose(cfg, {"studio": {"error": "no answer"}}, "test", {}, res, 60)
    assert caught.value.code == fp.FAILED


# ---- score ----

def test_busier_box_scores_lower(cfg):
    assert judged(cfg, "builder-a", load=5)["score"] < judged(cfg, "builder-a", load=1)["score"]


def test_jobs_running_now_count_before_the_load_shows_them(cfg):
    assert judged(cfg, "builder-a", running=6)["score"] == judged(cfg, "builder-a", load=6)["score"]


def test_swap_disk_and_slow_link_cost_points(cfg):
    base = judged(cfg, "studio")["score"]
    assert judged(cfg, "studio", swap_used_gb=6)["score"] < base
    assert judged(cfg, "studio", hdd=True)["score"] < base
    assert judged(cfg, "worker-mini", sync=True)["score"] < judged(cfg, "worker-mini")["score"]


@pytest.mark.parametrize("kind", ["build", "bench-prep"])
def test_spinning_disk_decides_between_equals_but_not_against_twice_the_threads(cfg, kind):
    ssd, hdd = (judged(cfg, "builder-a", kind, hdd=flag)["score"] for flag in (False, True))
    half = judged(cfg, "builder-a", kind, hdd=False, cores=4)["score"]
    assert half < hdd < ssd


def test_idle_fleet_leaves_hub_and_worker_mini_alone(cfg):
    order = [r["box"] for r in fp.rank(cfg, fleet(), "test", {}, [], sync=True)]
    assert set(order[:3]) == {"builder-a", "studio", "builder-b"}


def test_all_boxes_full_is_its_own_answer_with_the_least_overloaded_first(cfg, res, monkeypatch, capsys):
    probes = {"studio": facts("studio", load=5.9), "builder-b": facts("builder-b", load=6.4, cores=4), "worker-mini": facts("worker-mini", load=5)}
    assert fp.rank(cfg, probes, "test", {}, [])[0]["box"] == "worker-mini"
    with pytest.raises(fp.NoRoom, match="no box has room: worker-mini: 0.0 of 4 threads free"):
        fp.choose(cfg, probes, "test", {}, res, 60)
    monkeypatch.setattr(fp, "Reservations", lambda: res)
    monkeypatch.setattr(fp, "probe_all", lambda *_a: probes)
    monkeypatch.setattr(fp, "load_config", lambda _path: cfg)
    assert fp.main([]) == fp.FULL and "no box has room" in capsys.readouterr().err


# ---- reservations ----

def test_reservation_spreads_two_callers(cfg, res):
    probes = {n: facts(n) for n in ("studio", "builder-a")}
    first, _ = fp.choose(cfg, probes, "build", {}, res, 60)
    second, _ = fp.choose(cfg, probes, "build", {}, res, 60)
    assert {first["box"], second["box"]} == {"studio", "builder-a"}


def test_pick_reservation_expires(cfg, tmp_path):
    clock = [1000.0]
    res = fp.Reservations(tmp_path / "held", now=lambda: clock[0])
    with res:
        res.add("studio", "test", cfg["kind"]["test"], 60)
        assert len(res.active()) == 1
        clock[0] += 61
        assert res.active() == [] and not list(res.folder.glob("*.json"))


def test_reservation_of_a_dead_run_is_dropped(cfg, res):
    with res:
        path = res.add("studio", "test", cfg["kind"]["test"], None)
        assert len(res.active()) == 1
        path.write_text(json.dumps({**json.loads(path.read_text()), "start": "1"}))
        assert res.active() == []


def test_long_run_is_not_counted_on_top_of_its_own_load(cfg):
    assert judged(cfg, "builder-a", load=2, held=[held("builder-a", age=300)])["score"] == judged(cfg, "builder-a", load=2)["score"]


# ---- config and arguments ----

def test_hosts_come_from_the_manifest_and_new_is_left_out(cfg):
    assert set(cfg["box"]) == {*BOXES, "road-laptop"}
    assert fp.local_box(cfg, "BUILDER-A-pc") == "builder-a" and fp.local_box(cfg, "elsewhere") is None


def test_needs_are_parsed_and_typos_refused():
    assert fp.parse_needs(["avx2,ram=8", "cores=4"]) == {"avx2": True, "ram": 8.0, "cores": 4.0}
    assert fp.parse_needs([]) == {}
    for bad in (["avx512"], ["ram=lots"], ["ram"]):
        with pytest.raises(fp.PickError):
            fp.parse_needs(bad)


def test_command_after_the_dashes_is_left_alone():
    args, cmd = fp.parse_args(["run", "--kind", "build", "--", "make", "--kind", "x", "--", "y"])
    assert args.kind == "build" and cmd == ["make", "--kind", "x", "--", "y"]
    with pytest.raises(SystemExit):
        fp.parse_args(["run", "--kind", "build"])


def test_unknown_excluded_box_is_refused(capsys):
    if not Path("~/scripts/fleet-bootstrap/manifest.toml").expanduser().exists():
        pytest.skip("no manifest here")
    assert fp.main(["--exclude", "stduio"]) == fp.FAILED and "unknown box stduio" in capsys.readouterr().err


# ---- run (on this box) ----

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FLEET_PICK_FLOOR_DIRS", str(tmp_path / "home" / "bench-floor"))
    (tmp_path / "home").mkdir()
    return tmp_path / "home"


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "mypkg"
    for rel in ("a.py", ".git/x", "target/x", "sub/node_modules/x", "build/x", "sub/build/keep", ".env"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x")
    return root


def test_run_returns_the_exit_code_and_removes_the_scratch(cfg, home, tree, capfd):
    script = "pwd; find . -type f | sort; nice; exit 7"
    assert fp.run_job(cfg, "hub", True, ["sh", "-c", script], str(tree)) == 7
    out, err = capfd.readouterr()
    lines = out.split()
    assert lines[0].endswith("/mypkg") and lines[1:-1] == ["./a.py", "./sub/build/keep"]
    assert int(lines[-1]) >= 10
    assert "scratch removed" in err and list(home.iterdir()) == []


def test_run_removes_read_only_leftovers(cfg, home):
    assert fp.run_job(cfg, "hub", True, ["sh", "-c", "mkdir -p d/e; touch d/e/f; chmod 500 d/e d"], None) == 0
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("script", ["mkdir d; chmod 000 d", "mkdir -p a/b/c; touch a/b/c/f; chmod 000 a/b/c a/b a",
                                    "mkdir d; touch d/f; chmod 400 d", "mkdir d; ln -s /usr d/l; chmod 500 d"])
def test_a_closed_dir_is_removed_and_the_exit_code_stays(cfg, home, script):
    assert fp.run_job(cfg, "hub", True, ["sh", "-c", script + "; exit 3"], None) == 3
    assert list(home.iterdir()) == []


def test_a_failed_cleanup_is_reported_and_keeps_the_exit_code(home):
    code = (f"import sys; sys.path.insert(0, {str(HERE)!r}); import runner\n"
            "def refuse(path): raise PermissionError(13, 'not yours', path)\n"
            "runner.FLOOR_DIRS, runner.shutil.rmtree = (), refuse\n"
            "runner.os._exit(runner.main({'id': 'x', 'sub': '', 'cmd': ['sh', '-c', 'exit 7']}))")
    job = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert job.wait(30) == 7 and "could not remove" in job.stderr.read()


# ---- the box lock ----

@pytest.fixture
def lock(home):
    (home / "bench-floor").mkdir()
    return home / "bench-floor/.floor-referee.lock"


def test_no_timing_session_can_start_while_a_job_runs(cfg, home, lock):
    """What a referee does: an exclusive lock without waiting. Another job may still join."""
    script = f"flock -n {lock} true && echo free > {home}/seen; flock -s -n {lock} true && echo shared > {home}/joined; exit 0"
    assert fp.run_job(cfg, "hub", True, ["sh", "-c", script], None) == 0
    assert not (home / "seen").exists() and (home / "joined").exists()
    assert subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0  # let go afterwards


def test_a_job_does_not_start_beside_a_timing_session(cfg, home, lock, tree, capfd):
    import fcntl
    with open(lock, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert fp.run_job(cfg, "hub", True, ["touch", str(home / "ran")], str(tree)) == fp.FAILED
    assert "timing session" in capfd.readouterr().err
    assert [p.name for p in home.iterdir()] == ["bench-floor"]


def rsync_shim(tmp_path, monkeypatch, body):
    """The box's rsync with ``body`` run first; the caller's PATH finds it."""
    import shutil
    shim = tmp_path / "bin" / "rsync"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/bash\n{body}\nexec {shutil.which("rsync")} "$@"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}:{os.environ['PATH']}")


def is_free(lock):
    return subprocess.run(["flock", "-xn", str(lock), "true"]).returncode == 0


def wait_until(true, seconds=30):
    deadline = time.time() + seconds
    while not (got := true()) and time.time() < deadline:
        time.sleep(0.05)
    assert got
    return got


def running(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def test_the_copy_is_made_under_the_box_lock(cfg, home, lock, tree, tmp_path, monkeypatch, capfd):
    rsync_shim(tmp_path, monkeypatch, f"flock -xn {lock} true; echo timing could start: $?")
    assert fp.run_job(cfg, "hub", True, ["cat", "a.py"], str(tree)) == 0
    assert capfd.readouterr().out == "timing could start: 1\nx"
    assert is_free(lock)


def test_a_failed_copy_runs_nothing_and_lets_the_lock_go(cfg, home, lock, tree, tmp_path, monkeypatch):
    rsync_shim(tmp_path, monkeypatch, "exit 23")
    with pytest.raises(fp.PickError, match="rsync exit 23"):
        fp.run_job(cfg, "hub", True, ["touch", str(home / "ran")], str(tree))
    assert [p.name for p in home.iterdir()] == ["bench-floor"] and is_free(lock)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL])
def test_a_run_interrupted_in_the_copy_leaves_no_copy_and_no_lock(home, lock, tree, tmp_path, monkeypatch, sig):
    seen = tmp_path / "copier"
    rsync_shim(tmp_path, monkeypatch, f"echo $$ > {seen}\nexec -a rsync {sys.executable} -c 'import time; time.sleep(300)' \"$@\"")
    prog = (f"import sys; sys.path.insert(0, {str(HERE)!r}); import fleet_pick as fp\n"
            "cfg = {'probe': {'connect_sec': 1}, 'sync': {'exclude': []}}\n"
            f"sys.exit(fp.run_job(cfg, 'hub', True, ['true'], {str(tree)!r}))")
    caller = subprocess.Popen([sys.executable, "-c", prog])
    copier = int(wait_until(lambda: seen.exists() and seen.read_text().strip()))
    assert not is_free(lock)
    caller.send_signal(sig)
    caller.wait(30)
    wait_until(lambda: is_free(lock))
    assert not running(copier)
    wait_until(lambda: [p.name for p in home.iterdir()] == ["bench-floor"])


@pytest.mark.parametrize("start", ["setsid sleep 300 & echo $! > {pid}",
                                   "setsid sh -c 'sleep 300 & echo $! > {pid}'",
                                   "setsid sh -c 'trap \"\" TERM; echo $$ > {pid}; while :; do sleep 1; done' &"])
def test_no_process_of_a_job_outlives_it_whatever_its_session(cfg, home, lock, tmp_path, start):
    pid = tmp_path / "pid"
    script = start.format(pid=pid) + f"\nwhile ! [ -s {pid} ]; do sleep 0.05; done; exit 7"
    assert fp.run_job(cfg, "hub", True, ["sh", "-c", script], None) == 7
    assert not running(int(pid.read_text())) and is_free(lock)


def test_an_orphan_that_ends_during_the_job_is_gone_for_the_job(cfg, home, tmp_path):
    pid = tmp_path / "pid"
    script = (f"sh -c 'sleep 0.2 & echo $! > {pid}'; n=0\n"
              f"while kill -0 $(cat {pid}); do n=$((n+1)); [ $n -lt 100 ] || exit 9; sleep 0.05; done; exit 7")
    assert fp.run_job(cfg, "hub", True, ["sh", "-c", script], None) == 7


def test_the_lock_is_held_until_the_last_process_of_a_stopped_job_ended(home, lock, tmp_path):
    pid = tmp_path / "pid"
    job = {"id": "x", "sub": "", "cmd": ["setsid", "sh", "-c", f"trap '' TERM; echo $$ > {pid}; while :; do sleep 1; done"]}
    proc = subprocess.Popen([sys.executable, str(HERE / "runner.py"), json.dumps(job)], stdin=subprocess.PIPE)
    child = int(wait_until(lambda: pid.exists() and pid.read_text().strip()))
    proc.stdin.close()
    while not is_free(lock):
        time.sleep(0.02)
    assert not running(child)
    proc.wait(30)


def test_a_box_without_the_floor_runs_jobs_without_a_lock(cfg, home, monkeypatch):
    monkeypatch.setattr(runner, "FLOOR_DIRS", ("~/bench-floor",))
    assert runner.hold_box() is None


def test_missing_command_is_127_and_leaves_nothing(cfg, home):
    assert fp.run_job(cfg, "hub", True, ["no-such-command-here"], None) == 127
    assert list(home.iterdir()) == []


@pytest.mark.parametrize("sig,code", [(signal.SIGTERM, 143), (signal.SIGKILL, -9)])
def test_interrupted_run_ends_the_job_and_removes_the_scratch(home, sig, code):
    """Even when fleet-pick itself is killed: the runner sees its stdin close."""
    prog = (f"import sys; sys.path.insert(0, {str(HERE)!r}); import fleet_pick as fp\n"
            "cfg = {'probe': {'connect_sec': 1}, 'sync': {'exclude': []}}\n"
            "sys.exit(fp.run_job(cfg, 'hub', True, ['sh', '-c', 'echo $$ > pid; sleep 60 & sleep 60'], None))")
    proc = subprocess.Popen([sys.executable, "-c", prog])
    for _ in range(100):
        if found := [p for p in home.glob("fleet-pick-jobs/*/pid") if p.read_text().strip()]:
            break
        time.sleep(0.1)
    job = int(found[0].read_text())
    proc.send_signal(sig)
    assert proc.wait(30) == code
    deadline = time.time() + 15
    while (list(home.iterdir()) or os.path.exists(f"/proc/{job}")) and time.time() < deadline:
        time.sleep(0.1)
    assert list(home.iterdir()) == [] and not os.path.exists(f"/proc/{job}")


# ---- the shared probe ----

def proc(argv, comm="x", ppid=1, state="S"):
    return {"ppid": ppid, "state": state, "comm": comm, "argv": argv}


@pytest.mark.parametrize("argv,want", [
    (["python3", "-m", "bench_floor.canary", "--machine", "builder-a"], None),
    (["/usr/bin/python3", "/h/bin/bench-floor", "--config", "/c/parser.toml", "referee"], "referee running"),
    (["python3", "-c", "from bench_floor.cli import main; main()", "--config", "/c/parser-triage.toml", "referee"], "triage running"),
    (["/bin/bash", "/h/bin/drain-referees.sh"], "drain-referees.sh running"),
    (["/usr/bin/python3", "/h/bin/bench-floor", "--config", "/c/parser.toml", "start"], None),
    (["python3", "/h/bin/bench-floor", "desk", "--hypothesis", "make the referee faster"], None),
    (["ssh", "builder-a", "bench-floor --config /c/linter-triage.toml referee"], None),
    (["bash", "-c", "cat > referee-backlog.json"], None),
    ([], None),
])
def test_timing_session_is_read_from_the_process_list(argv, want):
    assert box_probe.timing_session({5: proc(argv)}, None, None) == want


def test_timing_session_is_read_from_units_and_the_lock():
    unit = "bench-drain-referees.service"
    assert box_probe.timing_session({}, {unit: "active"}, None) == f"{unit} active"
    assert box_probe.timing_session({}, {unit: "failed"}, None) is None
    assert box_probe.timing_session({}, None, "/x.lock") == "referee lock held"
    # a canary times only under the lock, so a waiting one leaves the box to others
    assert box_probe.timing_session({}, {"bench-canary-referee.service": "active"}, None) is None


def test_held_lock_is_seen_without_taking_it(tmp_path):
    import fcntl
    path = tmp_path / "lock"
    path.touch()
    assert box_probe.held_lock([str(path), str(tmp_path / "none")]) is None
    with open(path) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        if not box_probe._read("/proc/locks"):
            pytest.skip("no /proc/locks here")
        assert box_probe.held_lock([str(path)]) == str(path)
        fcntl.flock(handle, fcntl.LOCK_SH)  # a fleet-pick job, not a timing session
        assert box_probe.held_lock([str(path)]) is None


def test_one_cargo_with_many_rustc_is_one_build():
    table = {10: proc(["cargo", "build"], "cargo"), 11: proc(["rustc"], "rustc", 10), 12: proc(["rustc"], "rustc", 10),
             13: proc(["make"], "make", 10), 20: proc(["ninja"], "ninja"), 30: proc(["rustc"], "rustc", state="Z")}
    assert box_probe.running_jobs(table) == (2, 2)
    assert box_probe.running_jobs({1: proc(["cc1"], "cc1", 0), 2: proc(["python3", "-m", "pytest"], ppid=1)}) == (2, 1)


def test_probe_source_runs_on_its_own():
    """What ssh sends must not need a neighbour file."""
    argv = box_probe.ssh_command("box", fp.PROBE_SOURCE, "box_facts()")
    assert argv[-2] == "box" and len(argv[-1]) < 120_000
    out = subprocess.run(["sh", "-c", argv[-1]], capture_output=True, text=True, check=True, cwd="/").stdout
    assert set(json.loads(out)) == set(facts("hub"))
