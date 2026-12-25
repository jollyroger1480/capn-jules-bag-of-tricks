"""CLI wiring: every subcommand is reachable, errors are one line, and startup stays lazy."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bag_of_tricks import cli, config
from bag_of_tricks.cli import main as cli_main

REPO = Path(__file__).resolve().parents[1]
MOD_SRC = '''import os


def alpha():
    return 1


def beta():
    return alpha()


class Gamma:
    def run(self):
        return beta()
'''


@pytest.fixture(autouse=True)
def _cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "cache"))
    # run_compact reads the path as it was at import.
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "mod.py").write_text(MOD_SRC, encoding="utf-8")
    (root / "t.csv").write_text("name,qty\nbolt,4\nnut,9\n", encoding="utf-8")
    (root / "doc.md").write_text("# Title\n\n## Part\n\ntext\n", encoding="utf-8")
    return root


@pytest.fixture
def cfg_file(tmp_path: Path) -> Path:
    projects = tmp_path / "projects"
    for i in range(4):
        d = projects / f"demo-{i}"
        d.mkdir(parents=True)
        (d / "README.md").write_text("demo\n", encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for i in range(3):
        (scripts / f"demotool{i}.py").write_text('"""Demo tool."""\nprint(1)\n', encoding="utf-8")
    cfg = {
        "locations": {"local_host": "box", "project_roots": [str(projects)], "model_roots": [],
                      "static_locations": [], "ssh_hosts": []},
        "tools": {"sources": [{"path": str(scripts), "mode": "scripts"}], "mcp_servers_dir": "", "docs": [],
                  "overrides_file": str(tmp_path / "overrides.json")},
    }
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


# --- new subcommands -------------------------------------------------------------

@pytest.mark.parametrize(
    ("argv", "expect"),
    [
        (["run", "--tail", "3", "--", sys.executable, "-c", "print('ahoy')"], "ahoy"),
        (["recent", "{proj}", "--mtime"], "mod.py"),
        (["tree", "{proj}"], "mod.py"),
        (["refs", "alpha", "{proj}"], "mod.py:4"),
        (["csv", "{proj}/t.csv"], "qty"),
        (["outline", "{proj}/doc.md"], "Part"),
    ],
)
def test_new_subcommands_run(argv: list[str], expect: str, proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main([a.replace("{proj}", str(proj)) for a in argv]) == 0
    assert expect in capsys.readouterr().out


def test_run_passes_exit_code_through(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["run", "--", sys.executable, "-c", "raise SystemExit(3)"]) == 3


def test_help_lists_every_command_once(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_main(["--help"])
    assert exc.value.code == 0
    first_words = [ln.split()[0] for ln in capsys.readouterr().out.splitlines() if ln.startswith("  ") and ln.split()]
    names = [n for group in cli.COMMANDS.values() for n in group]
    assert len(names) == len(set(names))
    for name in names:
        assert first_words.count(name) == 1, name
        assert name in cli.PLUGINS or hasattr(cli, f"_cmd_{name}")


def test_no_command_prints_the_list(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main([]) == 0
    assert "  slice" in capsys.readouterr().out


def test_empty_git_folder_is_not_a_checkout(proj: Path) -> None:
    from bag_of_tricks.safety import git_root

    (proj.parent / ".git").mkdir()  # what some sandboxes leave behind
    assert git_root(proj) != proj.parent
    (proj / ".git").write_text("gitdir: elsewhere\n")  # a linked worktree
    assert git_root(proj / "sub") == proj


# --- slice -----------------------------------------------------------------------

def test_slice_one_two_and_range(proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from bag_of_tricks.slicer import slice_symbol

    f = proj / "mod.py"
    assert cli_main(["slice", str(f), "alpha"]) == 0
    assert capsys.readouterr().out == slice_symbol(f, "alpha")["text"]

    assert cli_main(["slice", str(f), "alpha", "Gamma"]) == 0
    out = capsys.readouterr().out
    assert "def alpha" in out and "class Gamma" in out and "def beta" not in out

    assert cli_main(["slice", str(f), "8-9"]) == 0
    out = capsys.readouterr().out
    assert "def beta" in out and "def alpha" not in out


def test_slice_missing_symbol_is_an_error(proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["slice", str(proj / "mod.py"), "alpha", "nope"]) == 1
    cap = capsys.readouterr()
    assert "def alpha" in cap.out
    assert "'nope' not found" in cap.err


@pytest.mark.parametrize("order", [["alpha", "--callers"], ["--callers", "alpha"]])
def test_slice_callers(order: list[str], proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["slice", str(proj / "mod.py"), *order]) == 0
    out = capsys.readouterr().out
    assert out.index("def alpha") < out.index("callers of alpha") < out.index("[beta]")


def test_slice_callers_json(proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["slice", str(proj / "mod.py"), "alpha", "--callers", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["callers"][0]["references"] == 1


def test_unknown_option_still_rejected(proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["slice", str(proj / "mod.py"), "alpha", "--bogus"], ["tree", str(proj), "extra"]):
        with pytest.raises(SystemExit) as exc:
            cli_main(argv)
        assert exc.value.code == 2


# --- errors ----------------------------------------------------------------------

def test_bad_config_and_missing_paths_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    missing = str(tmp_path / "missing")
    for argv in (
        ["--config", missing, "find", "x"],
        ["--config", missing, "tree", str(tmp_path)],
        ["--config", str(bad), "find", "x"],
        ["ctx", missing],
        ["map", missing],
        ["scrub", str(tmp_path), "--blocklist", missing],
        ["scrub", missing],
    ):
        assert cli_main(argv) == 2, argv
        cap = capsys.readouterr()
        assert cap.out == "" and len(cap.err.strip().splitlines()) == 1, argv


def test_init_may_name_a_config_that_does_not_exist(tmp_path: Path) -> None:
    target = tmp_path / "new" / "config.json"
    assert cli_main(["--config", str(target), "init"]) == 0
    assert json.loads(target.read_text(encoding="utf-8"))["locations"]


# --- scrub, hooks, fleet -----------------------------------------------------------

def test_scrub_unscanned_is_listed_and_strict_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bag_of_tricks import secret_scrub

    d = tmp_path / "src"
    d.mkdir()
    (d / "ok.txt").write_text("hi\n", encoding="utf-8")
    assert cli_main(["scrub", str(d)]) == 0
    capsys.readouterr()

    (d / "big.txt").write_text("x" * 100, encoding="utf-8")
    real = secret_scrub.scrub_directory
    monkeypatch.setattr(secret_scrub, "scrub_directory", lambda root, **kw: real(root, max_file_bytes=50, **kw))
    assert cli_main(["scrub", str(d)]) == 0
    out = capsys.readouterr().out
    assert "1 unscanned" in out and "[UNSCANNED] big.txt" in out
    assert cli_main(["scrub", str(d), "--strict"]) == 2
    assert "[UNSCANNED] big.txt" in capsys.readouterr().out
    assert cli_main(["scrub", str(d), "--strict", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["clean"] is False


def test_scrub_secret_is_masked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = "sk-" + "a1B2" * 10
    (tmp_path / "leak.txt").write_text(f"{fake}\n", encoding="utf-8")
    assert cli_main(["scrub", str(tmp_path / "leak.txt")]) == 2
    out = capsys.readouterr().out
    assert "[SECRET:" in out and fake not in out


def test_scrub_multiple_paths_aggregates_and_preserves_single(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    src, tests_d, docs = tmp_path / "src", tmp_path / "tests", tmp_path / "docs"
    for d in (src, tests_d, docs):
        d.mkdir()
    (src / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tests_d / "test_app.py").write_text("assert 1\n", encoding="utf-8")
    (docs / "guide.md").write_text("# guide\n", encoding="utf-8")

    # Single path & omitted path preserve exact single-path output
    assert cli_main(["scrub", str(src)]) == 0
    assert f"Scrubbed 1 files in {src.resolve()}:" in capsys.readouterr().out
    monkeypatch.chdir(src)
    assert cli_main(["scrub"]) == 0
    assert f"Scrubbed 1 files in {src.resolve()}:" in capsys.readouterr().out

    # Multi-path clean scan
    assert cli_main(["scrub", str(src), str(tests_d), str(docs)]) == 0
    out = capsys.readouterr().out
    assert "Scrubbed 3 files across 3 paths" in out and "0 secret hits" in out

    # Multi-path with hits across paths + junk cleanup + deduplicated identical path
    fake = "sk-" + "z9Y8" * 10
    (tests_d / "leak.py").write_text(f'K = "{fake}"\n', encoding="utf-8")
    (docs / "notes.txt").write_text(f'K = "{fake}"\n', encoding="utf-8")
    junk = src / "old.bak"
    junk.write_text("backup\n", encoding="utf-8")

    assert cli_main(["scrub", str(src), str(src), str(tests_d), str(docs), "--clean-junk", "--apply", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["files_scanned"] == 6
    assert payload["clean"] is False
    assert len(payload["roots"]) == 3
    hit_files = {h["file"] for h in payload["secret_hits"]}
    assert hit_files == {str(tests_d / "leak.py"), str(docs / "notes.txt")}
    assert payload["junk_cleanup"]["applied"] is True and not junk.exists()

    # Missing path fails cleanly with exit 2
    assert cli_main(["scrub", str(src), str(tmp_path / "missing")]) == 2
    cap = capsys.readouterr()
    assert cap.out == "" and "Scrub failed" in cap.err


@pytest.mark.parametrize("argv", [["hooks", "install"], ["map", "--install-hooks"]])
def test_hook_problems_exit_1(argv: list[str], proj: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _git(proj, "init", "-q")
    _git(proj, "config", "core.hooksPath", str(proj / ".git" / "hooks"))
    hook = proj / ".git" / "hooks" / "post-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/usr/bin/env python3\nprint(1)\n", encoding="utf-8")
    assert cli_main([*argv, str(proj)]) == 1
    assert "post-commit" in capsys.readouterr().err
    hook.unlink()
    assert cli_main([*argv, str(proj)]) == 0


def test_fleet_pick_warns_and_sync_fails(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bag_of_tricks import fleet_ops

    row = {"host": "tiny", "online": True, "load1": 0.1, "cpus": 2, "load_ratio": 0.05,
           "mem_avail_mb": 100, "root_disk_pct": 10.0}
    monkeypatch.setattr(fleet_ops, "probe_fleet", lambda cfg=None: [row])
    base = ["--config", str(cfg_file), "fleet"]
    assert cli_main([*base, "pick", "--min-free-mb", "4096"]) == 0
    cap = capsys.readouterr()
    assert cap.out.startswith("tiny") and "warning" in cap.err
    assert cli_main([*base, "pick", "--min-free-mb", "50"]) == 0
    assert capsys.readouterr().err == ""

    rows = [{"host": "a", "ok": True, "returncode": 0, "stderr": ""},
            {"host": "b", "ok": False, "returncode": 12, "stderr": "boom"}]
    monkeypatch.setattr(fleet_ops, "sync_to_fleet", lambda *a, **kw: rows)
    assert cli_main([*base, "sync", "x", "/y"]) == 1
    rows.pop()
    assert cli_main([*base, "sync", "x", "/y"]) == 0


def test_fleet_pick_all_ranks_hosts_and_shows_skip_reasons(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bag_of_tricks import fleet_ops

    rows = [
        {"host": "node-c", "online": False, "error": "timed out"},
        {"host": "node-b", "online": True, "load1": 0.1, "cpus": 8, "load_ratio": 0.012,
         "mem_avail_mb": 16000, "root_disk_pct": 50.0, "timing": "referee lock held"},
        {"host": "node-a", "online": True, "load1": 4.0, "cpus": 16, "load_ratio": 0.25,
         "mem_avail_mb": 15000, "root_disk_pct": 70.0, "timing": None},
        {"host": "tiny", "online": True, "load1": 0.05, "cpus": 2, "load_ratio": 0.025,
         "mem_avail_mb": 256, "root_disk_pct": 20.0, "timing": None},
        {"host": "full", "online": True, "load1": 0.1, "cpus": 4, "load_ratio": 0.025,
         "mem_avail_mb": 8000, "root_disk_pct": 97.0, "timing": None},
        {"host": "worker-a", "online": True, "load1": 0.26, "cpus": 4, "load_ratio": 0.065,
         "mem_avail_mb": 12617, "root_disk_pct": 38.0, "timing": None},
    ]
    monkeypatch.setattr(fleet_ops, "probe_fleet", lambda cfg=None: rows)
    base = ["--config", str(cfg_file), "fleet", "pick"]

    # Default single-line output stays 100% backward-compatible
    assert cli_main(base) == 0
    assert capsys.readouterr().out == "worker-a (load 0.26/4c, free RAM 12617 MB)\n"

    # --all ranks best-to-worst and explains skipped/locked/offline hosts
    assert cli_main([*base, "--all"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("#") and "REASON" in lines[0]
    order = [ln.split()[1] for ln in lines[1:]]
    assert order == ["worker-a", "node-a", "full", "tiny", "node-b", "node-c"]
    assert "picked" in lines[1]
    assert "eligible" in lines[2]
    assert "disk / 97% full" in lines[3]
    assert "low RAM (256 < 1024 MB)" in lines[4]
    assert "locked: timing (referee lock held)" in lines[5]
    assert "offline (timed out)" in lines[6]

    # --table alias + --json exposes ranked list
    assert cli_main([*base, "--table", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["best"]["host"] == "worker-a"
    assert [r["host"] for r in data["ranked"]] == ["worker-a", "node-a", "full", "tiny", "node-b", "node-c"]
    assert data["ranked"][0]["picked"] is True and data["ranked"][4]["status"] == "locked"

    # When all online hosts are timing-locked, --all still renders the table and exits 75
    locked_rows = [
        {"host": "dell", "online": True, "load1": 0.1, "cpus": 8, "load_ratio": 0.012,
         "mem_avail_mb": 16000, "root_disk_pct": 50.0, "timing": "referee lock held"},
        {"host": "retro", "online": False, "error": "timed out"},
    ]
    monkeypatch.setattr(fleet_ops, "probe_fleet", lambda cfg=None: locked_rows)
    assert cli_main([*base, "--all"]) == 75
    cap = capsys.readouterr()
    assert "locked: timing (referee lock held)" in cap.out
    assert "no host has room" in cap.err


# --- input decoding and search notes -----------------------------------------------

@pytest.mark.parametrize("source", ["file", "stdin"])
def test_json_and_log_accept_bom_and_bad_bytes(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for cmd, data in (("json", b'\xef\xbb\xbf{"a": "\xff"}'), ("log", b"\xef\xbb\xbfERROR: b\xffd\n")):
        name = "-"
        if source == "file":
            p = tmp_path / f"in.{cmd}"
            p.write_bytes(data)
            name = str(p)
        else:
            monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data), encoding="ascii"))
        assert cli_main([cmd, name]) == 0
        out = capsys.readouterr().out
        assert "\ufeff" not in out
        assert "\ufffd" in out


@pytest.mark.parametrize(("cmd", "term", "total"), [("find", "demo", 4), ("tool", "demotool", 3)])
def test_search_more_line_and_zero_hint(
    cmd: str, term: str, total: int, cfg_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["--config", str(cfg_file), cmd]
    assert cli_main([*base, term, "-n", "1"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"+{total - 1} more"
    assert cli_main([*base, term, "-n", "1", "--json"]) == 0
    cap = capsys.readouterr()
    doc = json.loads(cap.out)
    assert isinstance(doc, list) and len(doc) == 1
    assert cap.err == ""
    assert cli_main([*base, term]) == 0
    assert " more" not in capsys.readouterr().out

    assert cli_main([*base, "zzqqxx"]) == 0
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err == "no hits; try: bag grep zzqqxx\n"


@pytest.mark.parametrize("extra", [["1-1"], ["KEY"], ["1-1", "KEY"], ["--list"], ["1-1", "--callers"]])
def test_slice_refuses_a_secret_file(extra: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = tmp_path / ".env"
    env.write_text("KEY=plainvalue\n", encoding="utf-8")
    for as_json in ([], ["--json"]):
        assert cli_main(["slice", str(env), *extra, *as_json]) == 2
        cap = capsys.readouterr()
        assert cap.err == f"refusing to read secret file: {env}\n"
        assert "plainvalue" not in cap.out and bool(cap.out) == bool(as_json)


# --- startup -----------------------------------------------------------------------

@pytest.mark.parametrize("argv", [["--version"], ["grep", "alpha", "mod.py"]])
def test_startup_loads_only_what_it_needs(argv: list[str], proj: Path) -> None:
    code = (
        "import sys\n"
        "from bag_of_tricks.cli import main\n"
        "try:\n    main(sys.argv[1:])\n"
        "except SystemExit:\n    pass\n"
        "print('LOADED', *sorted(m for m in sys.modules if m.startswith('bag_of_tricks.')))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    res = subprocess.run([sys.executable, "-c", code, *argv], cwd=proj, env=env, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    loaded = set(res.stdout.splitlines()[-1].split()[1:])
    assert "bag_of_tricks.cli" in loaded
    assert not loaded & {"bag_of_tricks.fleet_ops", "bag_of_tricks.bench", "bag_of_tricks.fleet_map"}
    if argv == ["--version"]:
        assert loaded == {"bag_of_tricks.cli"}
