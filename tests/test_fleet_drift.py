"""Tests for fleet/fleet-drift: manifest, compare, push plan and copy, toolchain, sweep rules."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent / "fleet"
loader = importlib.machinery.SourceFileLoader("fleet_drift", str(HERE / "fleet-drift"))
spec = importlib.util.spec_from_loader("fleet_drift", loader)
fd = importlib.util.module_from_spec(spec)
loader.exec_module(fd)

NOW = time.mktime(time.strptime("20261222", "%Y%m%d"))
H = 3600


@pytest.fixture(scope="module")
def real():
    try:
        return fd.load_config()
    except FileNotFoundError as exc:  # worker boxes hold no swarm routing file
        pytest.skip(f"the real config loads only where fleet-drift is run from: {exc}")


def small(**tree):
    """Config with one tree ~/t on three boxes."""
    return {"hosts": {h: {"local": True} for h in ("hub", "studio", "worker-mini")},
            "tree": [{"root": "~/t", "hosts": ["hub", "studio", "worker-mini"], **tree}], "allow": []}


# ---- manifest ----

@pytest.mark.parametrize("key,where", [
    ("~/scripts/bench_runner/cli.py", {"hub", "studio", "worker-mini", "builder-a", "builder-b", "road-laptop"}),
    ("~/bench/configs/parser.toml", {"hub", "studio", "worker-mini", "builder-a", "builder-b", "road-laptop"}),
    ("~/projects/job-router/routing.json", {"hub", "studio"}),
    ("~/projects/job-router/swarm/swarm.py", {"hub", "studio"}),
    ("~/projects/job-router/swarm/leaf_config.py", {"hub", "studio", "worker-mini", "road-laptop"}),
    ("~/projects/job-router/hooks/guard_leaf_swarm.py", {"hub", "studio", "worker-mini", "road-laptop"}),
    ("~/bin/bench-runner", {"hub", "studio", "worker-mini", "builder-a", "builder-b", "road-laptop"}),
    ("~/bin/clean-junk", {"hub", "studio", "worker-mini"}),
    ("~/.agents/skills/plan/SKILL.md", {"hub", "worker-mini", "road-laptop"}),
    ("~/.agents/skills/private-notes/SKILL.md", set()),
])
def test_which_boxes_a_file_belongs_on(real, key, where):
    assert {h for h in real["default_hosts"] if fd.tree_for(real, h, key)} == where


def test_six_boxes_by_default(real):
    assert real["default_hosts"] == ["hub", "studio", "worker-mini", "builder-a", "builder-b", "road-laptop"]


def test_leaf_files_live_at_another_root_on_leaf_boxes(real):
    key = "~/projects/job-router/swarm/leaf_config.py"
    assert fd.path_on(real, "worker-mini", key) == "~/.local/share/swarm-leaf/leaf_config.py"
    assert fd.path_on(real, "studio", key) == key


@pytest.mark.parametrize("rel", ["parser.toml.bak-20261219", "workers.toml.pre-rewrite", "sub/x.toml", "x.env",
                                 "auth.json", "my-secret.txt", "id_ed25519"])
def test_backups_secrets_and_subdirs_never_belong(real, rel):
    assert fd.tree_for(real, "hub", "~/bench/configs/" + rel) is None


def test_allow_never_files_tracks_exact_path_without_weakening_guards(real, tmp_path):
    assert {h for h in real["default_hosts"]
            if fd.tree_for(real, h, "~/capn-jules-bag-of-tricks/bag_of_tricks/secret_scrub.py")} == set(real["default_hosts"])
    for blocked in ("bag_of_tricks/secret_keys.txt", ".env", "secrets/foo.py", "bag_of_tricks/x.key"):
        assert fd.tree_for(real, "hub", "~/capn-jules-bag-of-tricks/" + blocked) is None

    for rel in ("bag_of_tricks/secret_scrub.py", "bag_of_tricks/secret_keys.txt", ".env", "secrets/foo.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(rel)
    tree = {"root": "~/capn-jules-bag-of-tricks", "base": str(tmp_path), "recursive": True,
            "never": ["secret"], "never_files": [".env", "*.key"],
            "allow_never_files": ["bag_of_tricks/secret_scrub.py", ".env"]}
    assert set(fd.scan_local([tree])) == {"~/capn-jules-bag-of-tricks/bag_of_tricks/secret_scrub.py"}


def test_unknown_host_in_a_tree_is_an_error(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[hosts.hub]\nlocal = true\n[[tree]]\nroot = "~/x"\nhosts = ["hub", "nope"]\n')
    with pytest.raises(ValueError, match="nope"):
        fd.load_config(str(f))


def test_scan_agrees_with_the_manifest(tmp_path):
    for name in ("a.py", "a.py.bak-1", "b.txt", "private-desk/k.py", "sub/c.py", "__pycache__/m.py", "secret.py"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(name)
    tree = {"root": "~/t", "base": str(tmp_path), "suffixes": [".py"], "exclude": [".bak", "__pycache__"],
            "never": ["private-desk", "secret"], "recursive": True}
    assert set(fd.scan_local([tree])) == {"~/t/a.py", "~/t/sub/c.py"}
    assert set(fd.scan_local([{**tree, "recursive": False}])) == {"~/t/a.py"}


def test_scan_survives_a_link_loop(tmp_path):
    (tmp_path / "a").write_text("x")
    (tmp_path / "loop").symlink_to(tmp_path)
    out = fd.scan_local([{"root": "~/t", "base": str(tmp_path), "recursive": True, "follow_links": True}])
    assert list(out) == ["~/t/a"]


def test_broken_link_is_reported_and_never_a_source_or_a_target(tmp_path):
    (tmp_path / "a").symlink_to("/home/another-box/bin/a")
    got = fd.scan_local([{"root": "~/t", "base": str(tmp_path)}])
    assert got["~/t/a"][0] == fd.BROKEN
    good = {"~/t/a": ["x", 1, False]}
    row = fd.compare({"hub": good, "studio": got, "worker-mini": good}, small())[0]
    assert (row["source"], row["newer"], row["missing"]) == ("hub", [], [])
    assert fd.plan_push([row], small(), named=["~/t/a"], force=True)[0] == []
    assert fd.compare({"hub": got, "studio": good, "worker-mini": good}, small())[0]["source"] == "studio"


# ---- compare and push plan ----

def test_same_md5_is_not_drift():
    s = {"hub": {"~/t/a": ["x", 1]}, "studio": {"~/t/a": ["x", 2]}}
    assert fd.compare(s, small()) == []


def test_box_the_file_does_not_belong_on_is_not_missing():
    cfg = small()
    cfg["tree"][0]["hosts"] = ["hub", "studio"]
    s = {"hub": {"~/t/a": ["x", 1]}, "studio": {"~/t/a": ["x", 1]}, "worker-mini": {}}
    assert fd.compare(s, cfg) == []


def test_allowed_diff_is_dropped_only_when_others_agree():
    cfg = small()
    cfg["allow"] = [{"key": "~/t/a", "hosts": ["worker-mini"]}]
    ok = {"hub": {"~/t/a": ["a", 1]}, "studio": {"~/t/a": ["a", 1]}, "worker-mini": {"~/t/a": ["b", 9]}}
    assert fd.compare(ok, cfg) == []
    row = fd.compare({**ok, "studio": {"~/t/a": ["c", 1]}}, cfg)[0]
    assert "worker-mini" not in row["md5"]  # so a push can never touch it


def test_only_limits_a_key_to_its_boxes():
    cfg = small()
    s = {"hub": {}, "studio": {"~/t/a": ["x", 1]}, "worker-mini": {}}
    assert len(fd.compare(s, cfg)) == 1
    cfg["only"] = [{"keys": ["~/t/z", "~/t/a*"], "hosts": ["studio"], "reason": "studio launcher"}]
    assert fd.compare(s, cfg) == [] and fd.by_design(s, cfg) == {"studio launcher": ["~/t/a"]}
    cfg["only"][0]["hosts"] = ["studio", "worker-mini"]  # still drift between the boxes it belongs on
    assert fd.compare(s, cfg)[0]["missing"] == ["worker-mini"]


def test_a_broken_link_shows_even_where_a_rule_says_by_design():
    cfg = small()
    cfg["only"] = [{"keys": ["~/t/a"], "hosts": ["hub"], "reason": "hub app"}]
    dead = {"~/t/a": [fd.BROKEN, 1, True]}
    row = fd.compare({"hub": {"~/t/a": ["x", 1]}, "studio": dead, "worker-mini": {}}, cfg)[0]
    assert set(row["md5"]) == {"hub", "studio"}
    assert fd.compare({"hub": dead, "studio": dead, "worker-mini": dead}, small())  # broken everywhere is not in sync


def test_only_with_no_boxes_parks_a_group_and_a_push_cannot_touch_it():
    cfg = small(mirror=True)
    cfg["only"] = [{"keys": ["~/t/*"], "hosts": [], "reason": "parked"}]
    s = {"hub": {"~/t/a": ["x", 1]}, "studio": {"~/t/a": ["y", 1]}, "worker-mini": {}}
    assert fd.plan_push(fd.compare(s, cfg), cfg, named=["~/t/a"], force=True) == ([], [])


def test_by_design_is_empty_when_a_rule_hides_nothing():
    cfg = small()
    cfg["only"] = [{"keys": ["~/t/*"], "hosts": ["hub", "studio"], "reason": "r"}]
    same = {h: {"~/t/a": ["x", 1]} for h in ("hub", "studio", "worker-mini")}
    assert fd.by_design(same, cfg) == {}


@pytest.mark.parametrize("rule,match", [('hosts = ["nope"]\nreason = "x"', "nope"), ('hosts = ["hub"]', "reason")])
def test_bad_intended_difference_is_an_error(tmp_path, rule, match):
    f = tmp_path / "c.toml"
    f.write_text(f'[hosts.hub]\nlocal = true\n[[tree]]\nroot = "~/x"\nhosts = ["hub"]\n[[only]]\nkeys = ["~/x/a"]\n{rule}\n')
    with pytest.raises(ValueError, match=match):
        fd.load_config(str(f))


def test_tv_is_the_source_and_a_newer_copy_is_a_conflict():
    s = {"hub": {"~/t/a": ["x", 5]}, "studio": {"~/t/a": ["y", 9]}, "worker-mini": {"~/t/a": ["z", 1]}}
    rows = fd.compare(s, small())
    assert (rows[0]["source"], rows[0]["newest"], rows[0]["newer"]) == ("hub", "studio", ["studio"])
    copies, skipped = fd.plan_push(rows, small())
    assert copies == [{"key": "~/t/a", "source": "hub", "targets": ["worker-mini"]}] and "newer" in skipped[0]
    assert fd.plan_push(rows, small(), force=True)[0][0]["targets"] == ["studio", "worker-mini"]
    assert fd.plan_push(rows, small(), newest=True)[0] == [
        {"key": "~/t/a", "source": "studio", "targets": ["hub", "worker-mini"]}]


def test_missing_file_is_copied_only_when_mirrored_or_named():
    s = {"hub": {"~/t/a": ["x", 1]}, "studio": {"~/t/a": ["y", 0]}, "worker-mini": {}}
    rows = fd.compare(s, small())
    assert fd.plan_push(rows, small())[0][0]["targets"] == ["studio"]
    assert fd.plan_push(rows, small(), named=["~/t/"])[0][0]["targets"] == ["studio", "worker-mini"]
    assert fd.plan_push(rows, small(mirror=True))[0][0]["targets"] == ["studio", "worker-mini"]


def test_file_only_off_tv_needs_naming_even_in_a_mirror():
    rows = fd.compare({"hub": {}, "studio": {"~/t/a": ["x", 1]}, "worker-mini": {}}, small(mirror=True))
    assert fd.plan_push(rows, small(mirror=True))[0] == []
    assert fd.plan_push(rows, small(mirror=True), named=["~/t/a"])[0][0]["source"] == "studio"


def test_symlink_on_a_box_is_never_replaced():
    rows = fd.compare({"hub": {"~/t/a": ["x", 5, True]}, "studio": {"~/t/a": ["y", 1, True]}}, small())
    copies, skipped = fd.plan_push(rows, small(), force=True)
    assert copies == [] and "symlink" in skipped[0]


def two_boxes(tmp_path):
    (tmp_path / "hub/sub").mkdir(parents=True)
    (tmp_path / "real").mkdir(mode=0o700)
    (tmp_path / "studio").symlink_to(tmp_path / "real")  # studio keeps ~/bench behind a link
    cfg = {"hosts": {"hub": {"local": True}, "studio": {"local": True}}, "allow": [],
           "tree": [{"root": f"{tmp_path}/hub", "hosts": ["hub", "studio"], "recursive": True, "mirror": True,
                     "at": {"studio": f"{tmp_path}/studio"}}]}
    return cfg, tmp_path / "hub", tmp_path / "real"


def drift_of(cfg):
    scans, bad = fd.scan_all(cfg, ["hub", "studio"])
    assert not bad
    return fd.compare(scans, cfg)


def test_push_copies_and_reads_back(tmp_path):
    cfg, hub_box, studio = two_boxes(tmp_path)
    (hub_box / "sub/new file.sh").write_text("new")
    os.chmod(hub_box / "sub/new file.sh", 0o755)
    for box, text in ((hub_box, "AAA"), (studio, "BBB")):  # same size and time, other content
        (box / "same").write_text(text)
        os.utime(box / "same", (1000, 1000))
    copies, _ = fd.plan_push(drift_of(cfg), cfg)
    assert fd.push(copies, cfg) == {}
    assert drift_of(cfg) == []
    assert (studio / "same").read_text() == "AAA" and os.access(studio / "sub/new file.sh", os.X_OK)
    assert studio.stat().st_mode & 0o777 == 0o700 and (tmp_path / "studio").is_symlink()


def test_push_leaves_newer_copy_unless_forced_and_then_keeps_a_backup(tmp_path):
    cfg, hub_box, studio = two_boxes(tmp_path)
    (hub_box / "a").write_text("hub")
    os.utime(hub_box / "a", (1000, 1000))
    (studio / "a").write_text("edited on studio")
    copy = [{"key": f"{hub_box}/a", "source": "hub", "targets": ["studio"]}]
    fd.push(copy, cfg)  # became newer after the scan
    assert (studio / "a").read_text() == "edited on studio"
    fd.push(copy, cfg, force=True)
    assert (studio / "a").read_text() == "hub"
    backup = next(studio.glob("a.bak-*-drift"))
    assert backup.read_text() == "edited on studio" and fd.BACKUP.match(backup.name)


def test_one_dead_box_does_not_hide_the_others(monkeypatch):
    def agent(cfg, host, mode, arg):
        if host == "worker-mini":
            raise RuntimeError("no route")
        return {}
    monkeypatch.setattr(fd, "run_agent", agent)
    good, bad = fd.scan_all(small(), ["hub", "worker-mini"])
    assert list(good) == ["hub"] and "no route" in bad["worker-mini"]


def test_source_runs_on_a_box_without_the_tool(tmp_path):
    (tmp_path / "a").write_text("x")
    blob = json.dumps({"src": (HERE / "fleet-drift").read_text(), "mode": "scan",
                       "arg": [{"root": "~/t", "base": str(tmp_path)}]})
    out = subprocess.run(["python3", "-c", fd.BOOT], input=blob, capture_output=True, text=True, check=True).stdout
    assert list(json.loads(out)) == ["~/t/a"]


# ---- toolchain ----

def test_toolchain_flags_mismatch_but_not_an_intended_one():
    cfg = {"toolchain": {"tools": ["gcc", "rtk"], "allow": [{"tool": "rtk", "hosts": ["worker-mini"], "reason": "no AVX2"}]}}
    rows = fd.tool_rows({"hub": {"gcc": "13", "rtk": "2"}, "worker-mini": {"gcc": "12", "rtk": "1"}}, cfg)
    assert rows[0]["mismatch"] == ["worker-mini"]
    assert rows[1]["mismatch"] == [] and rows[1]["allowed"] == {"worker-mini": "no AVX2"}


# ---- sweep rules ----

def job(**kw):
    return {"job": "j1", "ref": "ada-w1", "worker": "claude@worker_mini", "host": "worker-mini", "cwd": "/w/ada-w1",
            "start": NOW - 2 * H, "end": None, "state": "running", "controller": "hub", **kw}


JOB = "20261220-002013-claude_worker_mini-07bf98a4"


def test_job_dir_age_and_running_job():
    old = NOW - 30 * H
    assert fd.keep_job_dir(JOB, old, NOW, 24, []) == ""
    assert fd.keep_job_dir(JOB + ".git", old, NOW, 24, []) == ""
    assert "younger" in fd.keep_job_dir(JOB, NOW - H, NOW, 24, [])
    long_job = job(start=NOW - 40 * H)
    assert "running" in fd.keep_job_dir(JOB, old, NOW, 24, [long_job])
    assert fd.keep_job_dir(JOB, old, NOW, 24, [{**long_job, "worker": "agy@worker_mini"}]) == ""
    assert fd.keep_job_dir("my-notes", old, NOW, 24, []) == "not a swarm job dir"


def test_tmp_build_only_named_dirs_and_no_running_job():
    names = ["parser-build"]
    assert fd.keep_tmp_build("parser-build", NOW - 30 * H, NOW, 24, [], names) == ""
    assert fd.keep_tmp_build("parser-build", NOW - 30 * H, NOW, 24, [job()], names)
    assert fd.keep_tmp_build("parser-build", NOW - H, NOW, 24, [], names)
    assert fd.keep_tmp_build("ada-s5b", NOW - 30 * H, NOW, 24, [], names)


def test_run_dir_age_and_live_owner():
    assert fd.keep_run("20261218-000000", NOW - 90 * H, NOW, 72, []) == ""
    assert "younger" in fd.keep_run("probe-20261221-000000", NOW - 20 * H, NOW, 72, [])
    assert "live" in fd.keep_run("20261218-000000", NOW - 90 * H, NOW, 72, [{"start": NOW - 91 * H}])
    assert fd.keep_run("bins", NOW - 90 * H, NOW, 72, [])


def test_backup_needs_a_date_and_three_full_days():
    old = NOW - 400 * H
    assert fd.keep_backup("ada.toml.bak-20261217-critic", old, NOW, 72) == ""
    assert fd.keep_backup("parser.toml.bak-20261219", old, NOW, 72)  # made some time that day
    assert fd.keep_backup("ada.toml.bak-20261217", NOW - H, NOW, 72)  # written to since
    for name in ("ada.toml", "ada.toml.bak", "x.bak-20269999", "x.bak-202612171"):
        assert fd.keep_backup(name, old, NOW, 72)


def test_queue_done_and_ledger_are_untouchable():
    for path in ("/data/x/queue/a.bak-20261201", "/data/x/done/a", "/h/bench/configs/parser-ledger.md.bak-20261201"):
        assert fd.untouchable(path)
    assert fd.untouchable("/h/bin/a.bak-20261201") == ""


CLEAN = {"registered": True, "locked": False, "dirty": False, "patch_saved": False, "reachable": True, "newest": 0}


def keep_wt(facts=None, jobs=None, live=()):
    jobs = [job(state="ended", end=NOW - 30 * H, start=NOW - 31 * H)] if jobs is None else jobs
    return fd.keep_worktree("/w/ada-w1", {**CLEAN, **(facts or {})}, jobs, list(live), NOW, 24)


def test_worktree_rules():
    assert keep_wt() == ""
    assert keep_wt(jobs=[job()]) == "running job"
    assert keep_wt(jobs=[job(cwd="/w/ada-w1b", state="ended")]) == "no job in the journal"
    assert "younger" in keep_wt(jobs=[job(state="ended", end=NOW - H)])
    assert "batch" in keep_wt(live=[{"dirs": ["/w/ada-w1"]}])
    assert "uncommitted" in keep_wt({"dirty": True})
    assert keep_wt({"dirty": True, "patch_saved": True}) == ""
    assert keep_wt({"reachable": False}) and keep_wt({"locked": True}) and keep_wt({"registered": False})


def test_journal_states():
    def rows(*events):
        return "\n".join(json.dumps({"event": e, "job": j, "pid": p, "start": 100.0, "end": 150.0})
                         for e, j, p in events)
    text = rows(("start", "a", 1), ("start", "b", 2), ("end", "a", 1), ("start", "c", 3), ("start", "d", 4))
    born = {2: 90.0, 3: None, 4: 5000.0}  # 3 is gone, 4 is another process with the old pid
    assert {j["job"]: j["state"] for j in fd.read_journal(text, born.get)} == {
        "a": "ended", "b": "running", "c": "ended", "d": "ended"}
    with pytest.raises(ValueError):
        fd.read_journal(text + '\n{"event": "sta')


def test_unreadable_journal_leaves_only_backups(real):
    args, notes = fd.sweep_args(real, ["hub", "worker-mini", "road-laptop"], {"hub": {"jobs": [], "live": []}}, {"studio": "down"})
    assert {h: list(a["classes"]) for h, a in args.items()} == {"hub": ["backups"], "worker-mini": ["backups"]}
    assert notes


def test_live_process_protects_its_dir(tmp_path):
    proc = subprocess.Popen(["sleep", "30"], cwd=tmp_path)
    try:
        held = fd.proc_paths()
        assert fd.in_use(str(tmp_path), held)
        assert not fd.in_use(str(tmp_path)[:-1], held)  # a longer name is another dir
    finally:
        proc.kill()
        proc.wait()


# ---- sweep on real dirs ----

def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def worktrees(tmp_path):
    repo, src, out = tmp_path / "repo", tmp_path / "src", tmp_path / "out"
    for d in (repo, src, out):
        d.mkdir()
    git(repo, "init", "-q")
    (repo / "f.py").write_text("one\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    for name in ("clean", "dirty", "saved", "partly"):
        git(repo, "worktree", "add", "-q", "--detach", str(src / name))
    for name in ("dirty", "saved", "partly"):
        (src / name / "f.py").write_text(f"{name}\n")
        (src / name / "new.py").write_text("untracked\n")
    for name in ("saved", "partly"):
        git(src / name, "add", "-A")
        diff = subprocess.run(["git", "diff", "--cached", "--binary"], cwd=src / name, capture_output=True).stdout
        (out / f"{name}.patch").write_bytes(diff)
        git(src / name, "reset", "-q")
    (src / "partly/new.py").write_text("changed after the patch was saved\n")
    (src / "clean/_swbuild").mkdir()
    (src / "clean/_swbuild/x.o").write_text("o")
    then = time.time() - 1
    jobs = [job(cwd=str(src / n), state="ended", start=then - 9, end=then) for n in ("clean", "dirty", "saved", "partly")]
    arg = {"host": "hub", "jobs": jobs, "live": [], "classes": {"worktrees": {
        "root": str(src), "patches": str(out), "build_dirs": ["_swbuild"], "hours": 0}}}
    time.sleep(0.05)
    return repo, src, arg


def test_worktree_sweep_lists_first_and_keeps_unsaved_work(worktrees):
    repo, src, arg = worktrees
    listed = [Path(i["path"]).name for i in fd.sweep_local(arg)["items"]]
    assert listed == ["clean", "saved"]
    assert len(list(src.iterdir())) == 4  # listing deleted nothing
    res = fd.sweep_local({**arg, "approve": [str(src / n) for n in ("clean", "saved", "dirty")]})
    assert all(i["deleted"] and not i["error"] for i in res["items"])
    assert sorted(p.name for p in src.iterdir()) == ["dirty", "partly"]
    left = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True).stdout
    assert "clean" not in left and "dirty" in left


def sweep_setup(tmp_path, monkeypatch):
    old = tmp_path / "bin/tool.bak-20261101"
    for name in ("tool", "tool.bak-20261101", "tool.bak-old", "run-ledger.bak-20261101"):
        (tmp_path / "bin").mkdir(exist_ok=True)
        (tmp_path / "bin" / name).write_text("x")
        os.utime(tmp_path / "bin" / name, (1000, 1000))
    (tmp_path / "bin/link.bak-20261101").symlink_to(old)
    conf = tmp_path / "c.toml"
    conf.write_text(f'''default_hosts = ["hub"]
tree = []
[hosts.hub]
local = true
[sweep]
controllers = ["hub"]
journal = "{tmp_path}/none.jsonl"
[sweep.backups]
hosts = ["hub"]
roots = ["{tmp_path}/bin"]
hours = 72
''')
    monkeypatch.setattr(fd, "live_swarms", lambda: [])
    return old, conf


def test_sweep_is_a_dry_run_by_default(tmp_path, monkeypatch, capsys):
    old, conf = sweep_setup(tmp_path, monkeypatch)
    before = sorted(os.listdir(tmp_path / "bin"))
    assert fd.main(["--config", str(conf), "--sweep"]) == 0
    out = capsys.readouterr().out
    assert str(old) in out and "dry run" in out
    assert sorted(os.listdir(tmp_path / "bin")) == before


def test_sweep_apply_prints_then_deletes_only_what_it_listed(tmp_path, monkeypatch, capsys):
    old, conf = sweep_setup(tmp_path, monkeypatch)
    assert fd.main(["--config", str(conf), "--sweep", "--apply"]) == 0
    out = capsys.readouterr().out
    assert out.index("will delete 1") < out.index("deleted 1 of 1")
    assert sorted(os.listdir(tmp_path / "bin")) == [
        "link.bak-20261101", "run-ledger.bak-20261101", "tool", "tool.bak-old"]


@pytest.mark.parametrize("argv", [["--apply"], ["--push", "--sweep"], ["--force"], ["~/bin/x"], ["--hosts", "nope"]])
def test_bad_flag_mixes_are_refused(real, argv):
    with pytest.raises(SystemExit):
        fd.main(argv)


def test_floor_rows_catches_stale_shas_and_respects_optional(real):
    got = {
        "hub": {"ada": "aaaa11111111", "linter": "dddd11111111", "faiss": "ffff11111111", "rust": "rrrr11111111"},
        "studio": {"ada": "aaaa11111111", "linter": "dddd11111111", "faiss": "0000stale000", "rust": "rrrr11111111"},
        "builder-b": {"ada": "aaaa11111111", "linter": "MISSING", "faiss": "ffff11111111", "rust": "MISSING"},
        "road-laptop": {"ada": "MISSING", "linter": "MISSING", "faiss": "1111stale111", "rust": "MISSING"},
    }
    cfg = {**real, "floors": {**real["floors"], "repos": ["ada", "linter", "faiss", "rust"]}}
    rows = {r["repo"]: r for r in fd.floor_rows(got, cfg)}
    assert rows["ada"]["mismatch"] == []
    assert rows["linter"]["mismatch"] == []   # builder_b & road-laptop missing is optional
    assert rows["runtime"]["mismatch"] == []    # builder_b & road-laptop missing is optional
    assert rows["faiss"]["mismatch"] == ["studio", "road-laptop"]  # stale SHA caught even on optional box!
    assert fd.exempt_reason(real, "worker-mini", "~/bin/bench-runner") is None


# ---- settle guard, ledger, nightly run ----

def git(path, *args):
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                   capture_output=True)


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """hub, studio and worker_mini as directories; every contact with a box is written to calls."""
    cfg = {"hosts": {h: {"local": True} for h in ("hub", "studio", "worker-mini")}, "allow": [],
           "auto": {"state": str(tmp_path / "state"), "notify": ["true"], "verify_days": 8},
           "tree": [{"root": f"{tmp_path}/hub", "hosts": ["hub", "studio", "worker-mini"], "recursive": True, "mirror": True,
                     "at": {h: f"{tmp_path}/{h}" for h in ("studio", "worker-mini")}}]}
    for h in cfg["hosts"]:
        (tmp_path / h).mkdir()
    calls, told, plain = [], [], fd.run_agent
    monkeypatch.setattr(fd, "tell", lambda c, text: told.append(text) or True)

    class Fleet:
        dead = set()

        def write(self, host, name, text, age=H):
            p = tmp_path / host / name
            p.write_text(text)
            os.utime(p, (time.time() - age,) * 2)
            return p

        def run(self, days=0.0, **kw):
            calls.clear()
            assert fd.unattended(cfg, ["hub", "studio", "worker-mini"], 15, now=time.time() + days * fd.DAY, **kw) in (0, 1, 2)
            return list(calls)

        def log(self):
            return (tmp_path / "state/fleet-drift.log").read_text()
    f = Fleet()
    f.cfg, f.told, f.dir = cfg, told, tmp_path

    def agent(c, h, m, a):
        calls.append((h, m))
        if h in f.dead:
            raise RuntimeError("no route")
        return plain(c, h, m, a)
    monkeypatch.setattr(fd, "run_agent", agent)
    return f


def test_first_run_reads_every_box_and_an_unchanged_night_contacts_none(fleet):
    fleet.write("hub", "a", "1")
    assert {h for h, _ in fleet.run()} == {"studio", "worker-mini"}
    assert (fleet.dir / "worker-mini/a").read_text() == "1"
    assert fleet.run() == []
    assert fleet.log().splitlines()[-1].endswith("run auto: no changes")


def test_changed_file_goes_only_to_the_boxes_that_differ(fleet):
    fleet.write("hub", "a", "old", age=2 * H)
    fleet.run()
    fleet.write("studio", "a", "new", age=2 * H)
    fleet.run(verify=True)  # the ledger knows studio already has it
    fleet.write("hub", "a", "new")
    assert {h for h, _ in fleet.run()} == {"worker-mini"}
    assert (fleet.dir / "worker-mini/a").read_text() == "new"
    assert fleet.log().count(f"push {fleet.dir}/hub/a -> worker_mini\n") == 1


@pytest.mark.parametrize("damage", ["missing", "unreadable", "other config", "too old"])
def test_an_unusable_ledger_means_every_box_is_read(fleet, damage):
    fleet.write("hub", "a", "1")
    fleet.run()
    ledger = fleet.dir / "state/ledger.json"
    if damage == "missing":
        ledger.unlink()
    elif damage == "unreadable":
        ledger.write_text(ledger.read_text()[:-20])
    elif damage == "other config":
        fleet.cfg["never_files"] = ["x"]
    assert {h for h, _ in fleet.run(days=9 if damage == "too old" else 0)} == {"studio", "worker-mini"}


def test_weekly_verify_finds_a_change_made_on_a_box(fleet):
    fleet.write("hub", "a", "good")
    fleet.run()
    fleet.write("studio", "a", "damaged", age=5 * H)
    assert fleet.run() == []  # behind the ledger's back
    assert {h for h, _ in fleet.run(verify=True)} == {"studio", "worker-mini"}
    assert (fleet.dir / "studio/a").read_text() == "damaged"  # verify copies nothing
    assert "behind: studio (1)" in fd.status_line(fleet.cfg)
    fleet.run()
    assert (fleet.dir / "studio/a").read_text() == "good"


def test_a_box_edit_newer_than_the_ledger_is_never_overwritten(fleet):
    fleet.write("hub", "a", "1", age=5 * H)
    fleet.run()
    fleet.write("studio", "a", "work on studio", age=H)
    fleet.write("hub", "a", "2", age=2 * H)
    fleet.run()
    assert (fleet.dir / "studio/a").read_text() == "work on studio"
    assert (fleet.dir / "worker-mini/a").read_text() == "2"
    assert "conflicts: 1" in fd.status_line(fleet.cfg)


def test_offline_box_is_retried_and_read_in_full(fleet):
    fleet.write("hub", "a", "1")
    fleet.dead = {"worker-mini"}
    fleet.run()
    assert "offline: worker-mini" in fd.status_line(fleet.cfg) and (fleet.dir / "studio/a").exists()
    fleet.dead = set()
    assert {h for h, _ in fleet.run()} == {"worker-mini"}
    assert (fleet.dir / "worker-mini/a").read_text() == "1"


def test_open_problem_is_told_once_after_a_day(fleet):
    fleet.dead = {"worker-mini"}
    fleet.run()
    assert fleet.told == []
    fleet.run(days=1)
    fleet.run(days=2)
    assert len(fleet.told) == 1 and "worker-mini" in fleet.told[0]
    fleet.dead = set()
    fleet.run(days=3)
    fleet.dead = {"worker-mini"}
    fleet.run(days=4, verify=True)
    fleet.run(days=5)
    assert len(fleet.told) == 2  # a new outage is a new problem


def test_second_run_at_the_same_time_does_nothing(fleet):
    fleet.write("hub", "a", "1")
    with open(Path(fd.state_dir(fleet.cfg)) / "lock", "w") as held:
        fd.fcntl.flock(held, fd.fcntl.LOCK_EX)
        assert fleet.run() == []
    assert not (fleet.dir / "studio/a").exists()


@pytest.mark.parametrize("case", ["fresh file", "uncommitted", "hold"])
def test_half_done_work_stays_home(fleet, case):
    if case == "uncommitted":
        fleet.write("hub", "a", "1")
        git(fleet.dir / "hub", "init", "-q")
        git(fleet.dir / "hub", "add", "a")
        git(fleet.dir / "hub", "commit", "-qm", "x")
        fleet.cfg["tree"][0]["exclude"] = [".git"]
    if case == "hold":
        fleet.cfg["tree"][0]["hold"] = "in progress"
    fleet.write("hub", "a", "half", age=60 if case == "fresh file" else H)
    fleet.run()
    assert not (fleet.dir / "studio/a").exists()
    fleet.run(days=1)
    assert bool(fleet.told) == (case == "uncommitted")  # a hold is meant; a day later the file is not fresh
    if case == "uncommitted":
        assert "waiting: hub (1)" in fd.status_line(fleet.cfg)
        git(fleet.dir / "hub", "commit", "-qam", "done")
        fleet.run(days=1)
    assert (fleet.dir / "studio/a").exists() == (case != "hold")


def test_dead_link_is_reported_unless_the_rule_says_so(fleet):
    root = fleet.cfg["tree"][0]["root"]
    scans = {"hub": {f"{root}/a": ["m", 1, True]}, "studio": {f"{root}/a": [fd.BROKEN, 1, True]}}
    rule = {"key": f"{root}/a", "hosts": ["studio"], "reason": "x"}
    assert len(fd.compare(scans, {**fleet.cfg, "allow": [rule]})) == 1
    assert fd.compare(scans, {**fleet.cfg, "allow": [{**rule, "dead_link": True}]}) == []


def test_files_wait_for_the_code_they_belong_to(fleet):
    code = fleet.dir / "code"
    code.mkdir()
    (code / "x.py").write_text("half")  # just written, so this tree is still being edited
    root = fleet.cfg["tree"][0]["root"]
    fleet.cfg["tree"] += [{"root": str(code), "hosts": ["hub"]}]
    fleet.cfg["together"] = [{"with": str(code), "keys": [f"{root}/a"]}]
    row = lambda k: {"key": f"{root}/{k}"}
    free, held = fd.split_held([row("a"), row("b")], fleet.cfg, {str(code): "x.py changed"})
    assert free == [row("b")] and held[str(code)][1] == 1
    assert fd.split_held([row("a"), row("b")], fleet.cfg, {})[0] == [row("a"), row("b")]


def test_a_tree_waits_while_its_clone_cannot_move(fleet, monkeypatch):
    fleet.write("hub", "a", "1", age=5 * H)
    root = fleet.cfg["tree"][0]["root"]
    monkeypatch.setattr(fd, "sync_repos", lambda *a, **k: ([], {root: "HEAD is not pushed yet"}, {}, {}))
    fleet.run()
    assert not (fleet.dir / "studio/a").exists()


def test_a_tree_whose_own_check_fails_stays_home(fleet):
    fleet.cfg["tree"][0]["check"] = f"grep -q good {fleet.dir}/hub/a"
    fleet.write("hub", "a", "bad")
    fleet.run()
    assert not (fleet.dir / "studio/a").exists()
    fleet.write("hub", "a", "good")
    fleet.run()
    assert (fleet.dir / "studio/a").read_text() == "good"


@pytest.fixture
def clones(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main", "hub")
    (tmp_path / "hub/a").write_text("1")
    git(tmp_path / "hub", "add", "a")
    git(tmp_path / "hub", "commit", "-qm", "1")
    git(tmp_path, "clone", "-q", "hub", "box")
    (tmp_path / "hub/a").write_text("2")
    (tmp_path / "hub/new").write_text("n")
    git(tmp_path / "hub", "add", "a", "new")
    git(tmp_path / "hub", "commit", "-qm", "2")
    sha = fd.git(str(tmp_path / "hub"), "rev-parse", "HEAD").stdout.strip()
    return tmp_path / "box", {"path": str(tmp_path / "box"), "url": str(tmp_path / "hub"), "sha": sha, "branch": "main"}


def test_clone_is_fast_forwarded_also_when_the_files_came_first(clones):
    box, arg = clones
    assert fd.pull_repo({**arg, "check": True})["why"] == "behind"
    (box / "a").write_text("2")
    (box / "new").write_text("n")
    assert fd.pull_repo(arg) == {"head": arg["sha"], "moved": True, "why": ""}
    assert fd.uncommitted(str(box)) == ""


def test_clone_with_its_own_work_is_left_alone(clones):
    box, arg = clones
    (box / "a").write_text("local edit")
    assert "uncommitted" in fd.pull_repo(arg)["why"]
    git(box, "commit", "-qam", "own")
    assert "commits of its own" in fd.pull_repo(arg)["why"]
    assert (box / "a").read_text() == "local edit"


def test_unpushed_commit_is_not_sent_to_the_clones(clones):
    box, _ = clones
    assert fd.source_commit({"path": str(box)})[2] == ""
    git(box, "commit", "-q", "--allow-empty", "-m", "local")
    assert "not pushed" in fd.source_commit({"path": str(box)})[2]
