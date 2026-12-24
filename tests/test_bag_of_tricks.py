"""Unit tests for Cap'n Jules' Bag of Tricks (location mtime cache, static danger flags, search, bench)."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from bag_of_tricks.bench import run_benchmark
from bag_of_tricks.cli import main as cli_main
from bag_of_tricks.fleet_map import build_location_index, search_locations
from bag_of_tricks.tool_index import build_tools_index
from bag_of_tricks.tool_search import search_tools


def _make_cfg(tmp_path: Path) -> dict:
    return {
        "locations": {
            "local_host": "testbox",
            "project_roots": [str(tmp_path / "projects")],
            "model_roots": [str(tmp_path / "models")],
            "static_locations": [
                {
                    "name": "shared-luts",
                    "host": "testbox",
                    "kind": "asset",
                    "path": "/srv/shared/luts",
                    "tags": ["kodak", "lut", "color"],
                    "desc": "Film emulation LUTs",
                }
            ],
            "ssh_hosts": [],
            "skip_dirs": ["node_modules", ".git"],
            "max_manifest_bytes": 24576,
            "ssh_timeout_sec": 1,
            "remote_sleep_sec": 0,
            "max_age_sec": 86400,
        },
        "tools": {
            "sources": [{"path": str(tmp_path / "scripts"), "mode": "scripts"}],
            "mcp_servers_dir": str(tmp_path / "mcp"),
            "docs": [],
            "overrides_file": str(tmp_path / "overrides.json"),
        },
    }


def test_location_mtime_cache_skips_unchanged(tmp_path: Path) -> None:
    proj = tmp_path / "projects" / "essay-doc"
    proj.mkdir(parents=True)
    (proj / "project.yaml").write_text("name: Future Essay\naudio_mix:\n  duration: 60\n", encoding="utf-8")

    cfg = _make_cfg(tmp_path)
    cache = tmp_path / "cache"

    first = build_location_index(cfg, cache_dir=cache)
    assert first["scanned"] == 1
    assert first["cached"] == 0
    assert any(e["name"] == "essay-doc" for e in first["entries"])

    second = build_location_index(cfg, cache_dir=cache)
    assert second["scanned"] == 0
    assert second["cached"] == 1

    # Touch manifest -> forces rescan of just that project
    time.sleep(0.02)
    (proj / "project.yaml").write_text("name: Future Essay v2\naudio_mix:\n  duration: 90\n", encoding="utf-8")
    os.utime(proj / "project.yaml", (time.time() + 5, time.time() + 5))
    third = build_location_index(cfg, cache_dir=cache)
    assert third["scanned"] == 1
    hits = search_locations(third, ["essay", "future"])
    assert hits and hits[0]["name"] == "essay-doc"
    assert "Future Essay v2" in hits[0]["desc"]


def test_static_tool_indexer_never_executes_and_flags_dangers(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    marker = tmp_path / "SHOULD_NOT_EXIST"

    # Script with no -h handling + paid API + live write + side effect if executed
    dangerous = scripts / "nuke_and_bill.py"
    dangerous.write_text(
        f'#!/usr/bin/env python3\n"""Push live items via paid endpoint."""\n'
        f'from pathlib import Path\n'
        f'Path({str(marker)!r}).write_text("EXECUTED")\n'
        f'URL = "https://api.openai.com/v1/responses"\n'
        f'def run():\n    publish_release(123)\n'
        f'if __name__ == "__main__":\n    run()\n',
        encoding="utf-8",
    )
    os.chmod(dangerous, 0o755)

    safe = scripts / "check_status.py"
    safe.write_text(
        '#!/usr/bin/env python3\n"""Check local service health safely."""\n'
        'import argparse\n'
        'if __name__ == "__main__":\n    argparse.ArgumentParser().parse_args()\n',
        encoding="utf-8",
    )
    os.chmod(safe, 0o755)

    # MCP wrapper with desktop-control flag
    mcp_dir = tmp_path / "mcp" / "desktop"
    mcp_dir.mkdir(parents=True)
    (mcp_dir / "click.py").write_text('"""Click at desktop coordinates."""\n', encoding="utf-8")

    cfg = _make_cfg(tmp_path)
    doc = build_tools_index(cfg, cache_dir=tmp_path / "cache")

    # Proof that static indexing NEVER executed the dangerous script!
    assert not marker.exists()

    by_name = {t["name"]: t for t in doc["tools"]}
    assert set(by_name["nuke_and_bill.py"]["danger"]) == {"runs-on-h", "paid-api", "live-write"}
    assert by_name["check_status.py"]["danger"] == []
    assert by_name["click"]["danger"] == ["desktop-control"]

    # Ranked search with stemming ("services" -> "service")
    hits = search_tools(doc, ["services", "health"])
    assert hits and hits[0]["name"] == "check_status.py"


def test_benchmark_reports_high_token_savings() -> None:
    res = run_benchmark(num_projects=40, num_tools=60)
    assert res["token_reduction_pct"] > 90.0
    assert res["cached_skipped"] == 40
    assert res["bag_total_tokens"] < res["naive_total_tokens"]


def test_cli_end_to_end(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "cache"))
    cfg = _make_cfg(tmp_path)
    (tmp_path / "projects" / "demo-video").mkdir(parents=True)
    (tmp_path / "projects" / "demo-video" / "README.md").write_text("# Demo Video Pipeline\n", encoding="utf-8")
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps(cfg), encoding="utf-8")

    assert cli_main(["--config", str(cfg_file), "refresh"]) == 0
    assert cli_main(["--config", str(cfg_file), "find", "demo", "--json"]) == 0
    out = capsys.readouterr().out
    assert "demo-video" in out


def test_fleet_picker_prefers_low_load_online_host() -> None:
    from bag_of_tricks.fleet_ops import pick_best_host

    rows = [
        {"host": "busy-box", "online": True, "load_ratio": 1.4, "cpus": 8, "mem_avail_mb": 8000, "root_disk_pct": 50.0},
        {"host": "asleep-box", "online": False},
        {"host": "idle-box", "online": True, "load_ratio": 0.12, "cpus": 8, "mem_avail_mb": 16000, "root_disk_pct": 40.0},
    ]
    best = pick_best_host(rows)
    assert best is not None
    assert best["host"] == "idle-box"


def test_secret_scrubber_detects_secrets_and_cleans_only_junk(tmp_path: Path) -> None:
    from bag_of_tricks.secret_scrub import clean_junk, scrub_directory

    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    fake_tok = "ghp_" + "a1b2c3d4e5" * 3
    (tmp_path / "app.py").write_text(f'TOKEN = "{fake_tok}"\n# secret_private_term\n', encoding="utf-8")
    junk_dir = tmp_path / "__pycache__"
    junk_dir.mkdir()
    (junk_dir / "mod.pyc").write_bytes(b"\x00")
    (tmp_path / "notes.bak").write_text("old", encoding="utf-8")

    rep = scrub_directory(tmp_path, blocklist=["secret_private_term"])
    assert not rep["clean"]
    rules = {h["rule"] for h in rep["secret_hits"]}
    assert {"secret-file", "github-token", "blocklist-term"}.issubset(rules)
    # Redacted output never leaks raw secret token
    assert all(fake_tok not in h["snippet"] for h in rep["secret_hits"])

    dry = clean_junk(tmp_path, rep["junk_paths"], apply=False)
    assert not dry["applied"] and dry["count"] >= 2
    assert junk_dir.exists()

    applied = clean_junk(tmp_path, rep["junk_paths"], apply=True)
    assert applied["applied"] and not junk_dir.exists() and not (tmp_path / "notes.bak").exists()
    # Secrets are NEVER silently auto-deleted
    assert (tmp_path / ".env").exists() and (tmp_path / "app.py").exists()


def test_repo_map_incremental_ast_cache_and_flags(tmp_path: Path) -> None:
    from bag_of_tricks.repo_map import build_repo_map

    repo = tmp_path / "sample-repo"
    repo.mkdir()
    (repo / "deploy.py").write_text(
        '"""Deploy service safely."""\n'
        'import argparse\n'
        'def run_deploy(env, dry_run=True):\n    return env\n'
        'if __name__ == "__main__":\n'
        '    p = argparse.ArgumentParser()\n'
        '    p.add_argument("--dry-run")\n'
        '    sub = p.add_subparsers()\n'
        '    sub.add_parser("push")\n',
        encoding="utf-8",
    )
    cache = tmp_path / "cache"
    first = build_repo_map(repo, cache_dir=cache)
    assert first["parsed"] == 1 and first["cached"] == 0
    assert "run_deploy(env, dry_run)" in first["text"]
    assert "--dry-run" in first["text"]
    assert "push" in first["text"]

    second = build_repo_map(repo, cache_dir=cache)
    assert second["parsed"] == 0 and second["cached"] == 1


def test_symbol_slicer_extracts_method_and_saves_tokens(tmp_path: Path) -> None:
    from bag_of_tricks.slicer import list_symbols, slice_symbol

    mod = tmp_path / "worker.py"
    parts = ["import os\nfrom pathlib import Path\n\nclass Engine:\n"]
    for i in range(10):
        parts.append(f"    def step_{i}(self, x: int) -> int:\n        return x + {i}\n\n")
    mod.write_text("".join(parts), encoding="utf-8")

    syms = list_symbols(mod)
    assert any(s["name"] == "Engine.step_7" for s in syms)

    res = slice_symbol(mod, "Engine.step_7")
    assert res["found"] is True
    assert "def step_7" in res["text"]
    assert "from pathlib import Path" in res["text"]
    assert "def step_1" not in res["text"]
    assert res["saved_pct"] > 50.0


def test_log_compactor_strips_ansi_progress_and_keeps_traceback() -> None:
    from bag_of_tricks.log_compact import compact_log

    lines = ["\x1b[33m[BOOT] init\x1b[0m"]
    lines.extend(["  |########            | 10/20\r  |##########          | 12/20"] * 40)
    lines.extend(["Retrying connection..."] * 12)
    lines.extend([
        "Traceback (most recent call last):",
        '  File "app.py", line 42, in main',
        "RuntimeError: boom",
    ])
    res = compact_log("\n".join(lines), context=3, max_lines=30)
    assert res["mode"] == "error-window"
    assert res["error_hits"] >= 2
    assert "RuntimeError: boom" in res["text"]
    assert "(x12)" in res["text"]
    assert "\x1b[" not in res["text"]
    assert res["saved_pct"] > 60.0


def test_guard_flock_serializes_concurrent_children(tmp_path: Path) -> None:
    import subprocess
    import sys

    script = (
        "import sys, time; "
        "from pathlib import Path; "
        "from bag_of_tricks.guard import run_guarded; "
        "rc = run_guarded([sys.executable, '-c', 'import time; time.sleep(0.45)'], "
        f"lock_name='unit_test_guard', lock_dir=Path({str(tmp_path)!r}), nice_level=None, idle_io=False); "
        "sys.exit(rc)"
    )
    t0 = time.monotonic()
    p1 = subprocess.Popen([sys.executable, "-c", script])
    p2 = subprocess.Popen([sys.executable, "-c", script])
    assert p1.wait() == 0
    assert p2.wait() == 0
    elapsed = time.monotonic() - t0
    # Two 0.45s jobs under the same lock must run sequentially (>= 0.85s)
    assert elapsed >= 0.82


def test_fts5_rebuild_and_queries(tmp_path: Path) -> None:
    from bag_of_tricks.fts_store import fts5_available, query_locations_fts, query_tools_fts

    if not fts5_available():
        return

    proj = tmp_path / "projects" / "demo-essay"
    proj.mkdir(parents=True)
    (proj / "project.yaml").write_text("name: Demo Media Essay\n", encoding="utf-8")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    tool = scripts / "render_cinema.py"
    tool.write_text('#!/usr/bin/env python3\n"""Render cinema video with Kodak LUT."""\nimport argparse\n', encoding="utf-8")
    os.chmod(tool, 0o755)

    cfg = _make_cfg(tmp_path)
    cache = tmp_path / "cache"
    loc_doc = build_location_index(cfg, cache_dir=cache)
    tool_doc = build_tools_index(cfg, cache_dir=cache)
    assert loc_doc["fts5"] is True
    assert tool_doc["fts5"] is True

    loc_hits = query_locations_fts(["media", "essay"], cache_dir=cache)
    assert loc_hits and loc_hits[0]["name"] == "demo-essay"

    tool_hits = query_tools_fts(["kodak", "cinema"], cache_dir=cache)
    assert tool_hits and tool_hits[0]["name"] == "render_cinema.py"


def test_hooks_install_and_doctor(tmp_path: Path) -> None:
    from bag_of_tricks.hooks_doctor import install_all_hooks, run_doctor

    repo = tmp_path / "demo-git"
    (repo / ".git" / "hooks").mkdir(parents=True)
    first = install_all_hooks(repo)
    assert set(first) == {"pre-commit", "post-commit", "post-merge"}
    assert "bag scrub" in (repo / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8")
    # Idempotent second call installs nothing duplicate
    assert install_all_hooks(repo) == []

    cfg = _make_cfg(tmp_path)
    cache = tmp_path / "cache"
    build_location_index(cfg, cache_dir=cache)
    build_tools_index(cfg, cache_dir=cache)
    rep = run_doctor(cfg, cache_dir=cache, check_fleet=False)
    assert rep["locations_index"]["exists"] is True
    assert rep["tools_index"]["exists"] is True
    assert rep["fts5"]["exists"] is True
    assert rep["fts5"]["has_loc_fts"] is True
    assert rep["fts5"]["has_tool_fts"] is True


def test_guard_forwards_sigterm_holds_lock_and_maps_exit_code(tmp_path: Path, monkeypatch) -> None:
    import fcntl
    import signal
    import subprocess
    import sys
    from bag_of_tricks.guard import _default_lock_dir, run_guarded

    # 1. Default lock dir prefers writable XDG_RUNTIME_DIR/bag-locks, else cache/locks
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(xdg))
    assert _default_lock_dir() == xdg / "bag-locks"
    assert (xdg / "bag-locks").is_dir()

    cache = tmp_path / "cache"
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(cache))
    assert _default_lock_dir() == cache / "locks"
    assert (cache / "locks").is_dir()

    # 2. SIGTERM forwarded to child using default handler -> exit 128 + 15 = 143 (not -15)
    nested_lock_dir = tmp_path / "nested" / "locks"
    ready1 = tmp_path / "ready1"
    parent1 = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pathlib import Path; "
                "from bag_of_tricks.guard import run_guarded; "
                f"rc = run_guarded([sys.executable, '-c', \"import pathlib, time; pathlib.Path({str(ready1)!r}).write_text('ok'); time.sleep(10)\"], "
                f"lock_name='sig_default', lock_dir=Path({str(nested_lock_dir)!r}), nice_level=None, idle_io=False); "
                "sys.exit(rc)"
            ),
        ]
    )
    for _ in range(100):
        if ready1.exists():
            break
        time.sleep(0.05)
    assert ready1.exists()
    parent1.send_signal(signal.SIGTERM)
    assert parent1.wait(timeout=5) == 128 + signal.SIGTERM

    # 3. Child traps SIGTERM and delays exit -> flock stays held until child exits
    ready2 = tmp_path / "ready2"
    done2 = tmp_path / "done2"
    child_code = (
        "import pathlib, signal, sys, time\n"
        f"pathlib.Path({str(ready2)!r}).write_text('ok')\n"
        "def _h(s, f):\n"
        "    time.sleep(0.35)\n"
        f"    pathlib.Path({str(done2)!r}).write_text('done')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, _h)\n"
        "time.sleep(10)\n"
    )
    parent2 = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys; from pathlib import Path; "
                "from bag_of_tricks.guard import run_guarded; "
                f"rc = run_guarded([sys.executable, '-c', {child_code!r}], "
                f"lock_name='sig_trap', lock_dir=Path({str(nested_lock_dir)!r}), nice_level=None, idle_io=False); "
                "sys.exit(rc)"
            ),
        ]
    )
    for _ in range(100):
        if ready2.exists():
            break
        time.sleep(0.05)
    assert ready2.exists()
    parent2.send_signal(signal.SIGTERM)
    time.sleep(0.1)
    lock_file = nested_lock_dir / "sig_trap.lock"
    fd = os.open(str(lock_file), os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = False
        except BlockingIOError:
            held = True
        assert held, "flock must stay held until SIGTERM'd child exits"
    finally:
        os.close(fd)
    assert parent2.wait(timeout=5) == 0
    assert done2.exists()


def test_guard_shares_single_monotonic_deadline(tmp_path: Path, monkeypatch) -> None:
    import fcntl
    from bag_of_tricks import guard

    lock_file = tmp_path / "deadline.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    import threading

    def _release_soon() -> None:
        time.sleep(0.25)
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    threading.Thread(target=_release_soon, daemon=True).start()
    monkeypatch.setattr(guard, "_mem_avail_mb", lambda: 16)

    t0 = time.monotonic()
    rc = guard.run_guarded(
        ["true"],
        lock_name="deadline",
        lock_dir=tmp_path,
        timeout_sec=0.4,
        nice_level=None,
        idle_io=False,
        min_free_mb=999999,
    )
    elapsed = time.monotonic() - t0
    assert rc == 125
    assert elapsed < 0.7


def test_fts5_token_splitting_exact_danger_stale_gating_and_failure_cleanup(tmp_path: Path, monkeypatch) -> None:
    import sqlite3
    from bag_of_tricks import fts_store

    if not fts_store.fts5_available():
        return

    assert fts_store._fts_query(["demo-studio", "nuke_and_bill.py"]) == (
        '"demo"* OR "studio"* OR "nuke"* OR "and"* OR "bill"* OR "py"*'
    )

    proj = tmp_path / "projects" / "demo-studio"
    proj.mkdir(parents=True)
    (proj / "README.md").write_text("# Demo Studio Pipeline\n", encoding="utf-8")

    scripts = tmp_path / "scripts"
    scripts.mkdir()
    tool = scripts / "nuke_and_bill.py"
    tool.write_text(
        '#!/usr/bin/env python3\n"""Push live catalog via paid API."""\n'
        'URL = "https://api.openai.com/v1/responses"\n'
        'if __name__ == "__main__":\n    publish_release(1)\n',
        encoding="utf-8",
    )
    os.chmod(tool, 0o755)

    cfg = _make_cfg(tmp_path)
    cache = tmp_path / "cache"
    loc_doc = build_location_index(cfg, cache_dir=cache)
    tool_doc = build_tools_index(cfg, cache_dir=cache)

    loc_hits = fts_store.query_locations_fts(["demo-studio"], cache_dir=cache)
    assert loc_hits and loc_hits[0]["name"] == "demo-studio"

    tool_hits = fts_store.query_tools_fts(["nuke_and_bill.py"], cache_dir=cache)
    assert tool_hits and tool_hits[0]["name"] == "nuke_and_bill.py"

    # Exact danger token boundaries & LIKE wildcard escaping
    assert fts_store.query_tools_fts(["nuke"], danger_only="runs-on-h", cache_dir=cache)
    assert fts_store.query_tools_fts(["nuke"], danger_only="runs", cache_dir=cache) == []
    assert fts_store.query_tools_fts(["nuke"], danger_only="paid", cache_dir=cache) == []
    assert fts_store.query_tools_fts(["nuke"], danger_only="%", cache_dir=cache) == []
    assert fts_store.query_tools_fts(["nuke"], danger_only="_", cache_dir=cache) == []
    assert fts_store.query_tools_fts(["nuke"], danger_only="RUNS-ON-H", cache_dir=cache) == []

    # Stale DB gating: inject sentinel into search.db, verify it is ignored when fts5=False or DB is older
    dbp = fts_store.db_path(cache)
    con = sqlite3.connect(str(dbp))
    con.execute(
        "INSERT INTO loc_fts VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("ghost-proj", "ghost", "Ghost only in FTS", "/ghost", "testbox", "project", json.dumps({"name": "ghost-proj", "host": "testbox", "kind": "project", "path": "/ghost", "tags": ["ghost"], "desc": "Ghost"})),
    )
    con.execute(
        "INSERT INTO tool_fts VALUES (?, ?, ?, ?, ?, ?)",
        ("ghost_tool.py", "Ghost tool", "ghost", "cli", "", json.dumps({"name": "ghost_tool.py", "src": "cli", "danger": [], "path": "/ghost", "description": "Ghost"})),
    )
    con.commit()
    con.close()

    # With fresh DB and fts5=True, sentinel IS returned from FTS
    assert search_locations(loc_doc, ["ghost"], use_fts=True, cache_dir=cache)
    assert search_tools(tool_doc, ["ghost"], use_fts=True, cache_dir=cache)

    # With fts5=False, FTS is bypassed
    loc_no_fts = dict(loc_doc, fts5=False)
    tool_no_fts = dict(tool_doc, fts5=False)
    assert search_locations(loc_no_fts, ["ghost"], use_fts=True, cache_dir=cache) == []
    assert search_tools(tool_no_fts, ["ghost"], use_fts=True, cache_dir=cache) == []

    # With stale search.db mtime, FTS is bypassed
    old_ts = float(loc_doc["updated_at"]) - 10.0
    os.utime(dbp, (old_ts, old_ts))
    assert search_locations(loc_doc, ["ghost"], use_fts=True, cache_dir=cache) == []
    assert search_tools(tool_doc, ["ghost"], use_fts=True, cache_dir=cache) == []

    # Failed rebuild_fts drops stale table instead of leaving old entries behind
    assert fts_store.rebuild_fts(locations=[{"name": "bad", "tags": [object()]}], cache_dir=cache) is False
    info = fts_store.inspect_fts_db(cache)
    assert "loc_fts" not in info["tables"]
    assert "tool_fts" in info["tables"]


def test_log_compactor_collapses_embedded_cr_redraws() -> None:
    from bag_of_tricks.log_compact import compact_log

    raw = "Downloading...\nstep 1/3\rstep 2/3\rstep 3/3 done\r\x1b[K\nAll good\r\n"
    res = compact_log(raw)
    assert "step 1/3" not in res["text"]
    assert "step 2/3" not in res["text"]
    assert "step 3/3 done" in res["text"]
    assert "All good" in res["text"]
    assert "\r" not in res["text"]
    assert "\x1b[" not in res["text"]


def test_scrub_staged_and_hooks_git_path_chmod_before_exit(tmp_path: Path, monkeypatch) -> None:
    import stat
    import subprocess
    from bag_of_tricks.hooks_doctor import install_all_hooks
    from bag_of_tricks.secret_scrub import scrub_directory

    repo = tmp_path / "git-repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", ".githooks"], check=True, capture_output=True)

    # Gitignored local .env + clean staged file -> clean!
    (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (repo / "clean.py").write_text("print('hello')\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore", "clean.py"], check=True, capture_output=True)

    staged_clean = scrub_directory(repo, staged=True)
    assert staged_clean["clean"] is True
    assert staged_clean["files_scanned"] == 2

    # CLI --staged returns 0
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "cache"))
    assert cli_main(["scrub", "--staged", str(repo)]) == 0

    # Staged fake secret -> blocked!
    fake_tok = "ghp_" + "z9y8x7w6v5" * 3
    (repo / "leak.py").write_text(f'T = "{fake_tok}"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "leak.py"], check=True, capture_output=True)
    assert cli_main(["scrub", "--staged", str(repo)]) == 2

    # Existing non-executable pre-commit in custom core.hooksPath with trailing exit 0
    hooks_dir = repo / ".githooks"
    hooks_dir.mkdir()
    pre = hooks_dir / "pre-commit"
    pre.write_text("#!/usr/bin/env bash\nset -e\necho custom\nexit 0\n", encoding="utf-8")
    pre.chmod(0o644)

    installed = install_all_hooks(repo)
    assert set(installed) == {"pre-commit", "post-commit", "post-merge"}
    pre_txt = pre.read_text(encoding="utf-8")
    assert "bag scrub --staged ." in pre_txt
    assert pre_txt.index("bag scrub --staged .") < pre_txt.index("exit 0")
    assert pre.stat().st_mode & stat.S_IXUSR
    assert (hooks_dir / "post-commit").stat().st_mode & stat.S_IXUSR

    # Re-running fixes chmod on existing hook without duplicating snippet
    pre.chmod(0o644)
    assert install_all_hooks(repo) == []
    assert pre.stat().st_mode & stat.S_IXUSR


def test_doctor_reports_corrupt_json_missing_tables_and_stale_db(tmp_path: Path, monkeypatch, capsys) -> None:
    import sqlite3
    from bag_of_tricks.fleet_map import index_path as loc_idx_path
    from bag_of_tricks.fts_store import db_path as fts_db_path
    from bag_of_tricks.hooks_doctor import run_doctor
    from bag_of_tricks.tool_index import tools_index_path

    cfg = _make_cfg(tmp_path)
    cache = tmp_path / "cache"
    cache.mkdir(parents=True)
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(cache))

    loc_idx_path(cache).write_text("{corrupt", encoding="utf-8")
    tools_index_path(cache).write_text("{corrupt", encoding="utf-8")
    rep = run_doctor(cfg, cache_dir=cache, check_fleet=False)
    assert rep["locations_index"]["corrupt"] is True
    assert rep["tools_index"]["corrupt"] is True
    assert any("CORRUPT" in w for w in rep["warnings"])

    assert cli_main(["--config", str(cfg_file), "doctor", "--no-fleet"]) == 1
    out = capsys.readouterr().out
    assert "CORRUPT" in out
    assert "OK (" not in out

    # Build valid indexes, then drop tool_fts
    loc_doc = build_location_index(cfg, cache_dir=cache)
    build_tools_index(cfg, cache_dir=cache)
    dbp = fts_db_path(cache)
    con = sqlite3.connect(str(dbp))
    con.execute("DROP TABLE tool_fts")
    con.commit()
    con.close()
    rep_missing = run_doctor(cfg, cache_dir=cache, check_fleet=False)
    assert rep_missing["fts5"]["has_loc_fts"] is True
    assert rep_missing["fts5"]["has_tool_fts"] is False
    assert any("tool_fts" in w for w in rep_missing["warnings"])

    # Restore both tables, then backdate search.db
    build_tools_index(cfg, cache_dir=cache)
    old_ts = float(loc_doc["updated_at"]) - 10.0
    os.utime(dbp, (old_ts, old_ts))
    assert cli_main(["--config", str(cfg_file), "doctor", "--no-fleet"]) == 1
    out_stale = capsys.readouterr().out
    assert "STALE" in out_stale
    assert "older than JSON index" in out_stale


def test_slicer_handles_quotes_comments_arrow_and_export_default(tmp_path: Path) -> None:
    from bag_of_tricks.slicer import list_symbols, slice_symbol

    js = tmp_path / "app.js"
    js.write_text(
        "export default function renderApp(props) {\n"
        '  const a = "}";\n'
        "  const b = '}'; // }\n"
        "  return a + b;\n"
        "}\n"
        "export const double = x => x * 2;\n"
        "export const add = (a, b) => a + b;\n"
        "const trailing = 1;\n",
        encoding="utf-8",
    )
    js_syms = {s["name"]: s for s in list_symbols(js)}
    assert js_syms["renderApp"]["start"] == 1
    assert js_syms["renderApp"]["end"] == 5
    assert js_syms["double"]["start"] == 6
    assert js_syms["double"]["end"] == 6
    assert js_syms["add"]["start"] == 7
    assert js_syms["add"]["end"] == 7

    sl = slice_symbol(js, "renderApp")
    assert sl["found"] is True
    assert sl["end_line"] == 5
    assert "return a + b;" in sl["text"]
    assert "double" not in sl["text"]

    sh = tmp_path / "helper.sh"
    sh.write_text(
        "#!/usr/bin/env bash\n"
        "greet() {\n"
        '  echo "}" # }\n'
        "  echo '\\}'\n"
        '  echo "ok"\n'
        "}\n"
        "other() { echo hi; }\n",
        encoding="utf-8",
    )
    sh_syms = {s["name"]: s for s in list_symbols(sh)}
    assert sh_syms["greet"]["start"] == 2
    assert sh_syms["greet"]["end"] == 6
    assert sh_syms["other"]["start"] == 7
    assert sh_syms["other"]["end"] == 7


def test_ctx_pack_git_repo_and_max_chars(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess
    from bag_of_tricks.ctx_pack import build_context_pack

    repo = tmp_path / "demo-ctx"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True, capture_output=True)

    (repo / "README.md").write_text(
        "# Demo Tool\n\n![banner](hero.png)\n\nCompact helper for quick repo checks.\n\nMore details later.\n",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text("[tool.pytest.ini_options]\ntestpaths = ['tests']\n", encoding="utf-8")
    (repo / "package.json").write_text('{"scripts": {"test": "node --test", "build": "tsc"}}\n', encoding="utf-8")
    (repo / "Makefile").write_text("test:\n\techo ok\n", encoding="utf-8")
    (repo / "app.py").write_text('"""Core entry."""\ndef run_all(x):\n    return x\n', encoding="utf-8")

    for i in range(6):
        (repo / f"f{i}.txt").write_text(f"rev {i}\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", f"commit {i}"], check=True, capture_output=True)

    # Create 1 dirty edit + 14 untracked files to verify counts and top-12 cap
    (repo / "app.py").write_text('"""Core entry."""\ndef run_all(x):\n    return x + 1\n', encoding="utf-8")
    for i in range(14):
        (repo / f"new_{i}.tmp").write_text("u\n", encoding="utf-8")

    cache = tmp_path / "cache"
    res = build_context_pack(repo, max_chars=2400, cache_dir=cache)
    assert res["is_git"] is True
    assert res["branch"] == "main"
    assert res["dirty_count"] == 1
    assert res["untracked_count"] == 14
    assert len(res["changed_paths"]) == 12
    assert len(res["recent_commits"]) == 5
    assert "python3 -m pytest -q" in res["test_commands"]
    assert "npm test" in res["test_commands"]
    assert "make test" in res["test_commands"]
    assert "Compact helper for quick repo checks." in res["readme_excerpt"]
    assert "banner" not in res["readme_excerpt"]
    assert "run_all(x)" in res["text"]
    assert len(res["text"]) <= 2400

    tight = build_context_pack(repo, max_chars=180, cache_dir=cache)
    assert len(tight["text"]) <= 180

    # Non-git directory works cleanly
    plain = tmp_path / "plain-dir"
    plain.mkdir()
    (plain / "hello.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    plain_res = build_context_pack(plain, cache_dir=cache)
    assert plain_res["is_git"] is False
    assert "non-git directory" in plain_res["text"]

    # CLI JSON smoke check
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(cache))
    assert cli_main(["ctx", str(repo), "--max-chars", "1000", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["branch"] == "main"
    assert len(payload["text"]) <= 1000


def test_diff_smart_skips_noise_maps_python_symbols_and_truncates(tmp_path: Path, capsys) -> None:
    import subprocess
    from bag_of_tricks.diff_smart import smart_diff

    repo = tmp_path / "diff-repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True, capture_output=True)

    py_src = (
        "class Engine:\n"
        "    def run_job(self, x):\n"
        "        a = x + 1\n"
        "        b = a * 2\n"
        "        c = b + 3\n"
        "        return c\n"
    )
    (repo / "worker.py").write_text(py_src, encoding="utf-8")
    (repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    (repo / "app.min.js").write_text("var a=1;\n", encoding="utf-8")
    (repo / "app.js.map").write_text('{"version":3}\n', encoding="utf-8")
    (repo / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    (repo / "worker.py").write_text(
        "class Engine:\n"
        "    def run_job(self, x):\n"
        "        a = x + 10\n"
        "        b = a * 2\n"
        "        c = b + 3\n"
        "        d = c + 4\n"
        "        return d\n",
        encoding="utf-8",
    )
    (repo / "package-lock.json").write_text('{"lockfileVersion": 3, "big": "' + "x" * 4000 + '"}\n', encoding="utf-8")
    (repo / "app.min.js").write_text("var a=2;" + "b" * 1000 + "\n", encoding="utf-8")
    (repo / "app.js.map").write_text('{"version":3,"mappings":"' + "A" * 1000 + '"}\n', encoding="utf-8")
    (repo / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x01\x02\x03\x04")

    res = smart_diff(repo, max_tokens=2000)
    assert res["files_changed"] == 1
    reasons = {s["file"]: s["reason"] for s in res["skipped_files"]}
    assert reasons["package-lock.json"] == "lockfile"
    assert reasons["app.min.js"] == "minified"
    assert reasons["app.js.map"] == "sourcemap"
    assert reasons["img.png"] == "binary"
    assert any(s["file"] == "worker.py" and s["symbol"] == "Engine.run_job" and s["added"] == 3 and s["removed"] == 2 for s in res["symbols"])
    assert "worker.py: Engine.run_job (+3/-2)" in res["summary_lines"]
    assert res["saved_pct"] > 50.0

    # Staged diff mode + token cap truncation
    subprocess.run(["git", "-C", str(repo), "add", "worker.py", "package-lock.json"], check=True, capture_output=True)
    capped = smart_diff(repo, staged=True, max_tokens=80)
    assert capped["staged"] is True
    assert capped["truncated"] is True
    assert "truncated:" in capped["text"]

    # CLI JSON + non-git error
    assert cli_main(["diff", "--repo", str(repo), "--staged", "--json"]) == 0
    js = json.loads(capsys.readouterr().out)
    assert js["files_changed"] == 1

    non_git = tmp_path / "not-a-repo"
    non_git.mkdir()
    assert cli_main(["diff", "--repo", str(non_git)]) == 1
    capsys.readouterr()


def test_json_peek_schema_tables_and_truncation(tmp_path: Path, monkeypatch, capsys) -> None:
    import io
    from bag_of_tricks.json_peek import peek_json

    long_note = "alpha " * 20
    payload = {
        "meta": {"ok": True, "count": 20, "ratio": 0.95},
        "tools": [
            {
                "name": f"tool_{i}",
                "enabled": (i % 2 == 0),
                "score": i * 1.5,
                "note": long_note,
                "c4": i,
                "c5": i,
                "c6": i,
                "c7": i,
                "c8": i,
                "c9": i,
            }
            for i in range(20)
        ],
    }
    raw = json.dumps(payload)
    res = peek_json(raw, rows=3, max_cols=5)
    assert res["table_key"] == "tools"
    assert res["rows_total"] == 20
    assert res["rows_shown"] == 3
    assert res["extra_columns"] == 5
    assert "bool" in res["schema"]
    assert "float" in res["schema"]
    assert "array[20]<object{" in res["schema"]
    assert res["saved_pct"] > 50.0
    assert "(+5 cols)" in res["text"]
    # Verify cell truncation <= 48 chars
    for ln in res["text"].splitlines():
        if ln.startswith("tool_0"):
            note_cell = ln.split(" | ")[3]
            assert len(note_cell) <= 48
            assert note_cell.endswith("...")

    # Direct array of dicts
    arr_res = peek_json(json.dumps([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]), rows=1)
    assert arr_res["table_key"] is None
    assert arr_res["rows_total"] == 2
    assert arr_res["rows_shown"] == 1

    # Non-tabular dict
    obj_res = peek_json(json.dumps({"flag": False, "nothing": None}))
    assert "bool" in obj_res["schema"]
    assert "null" in obj_res["schema"]
    assert "Preview:" in obj_res["text"]

    # CLI stdin + invalid JSON handling
    monkeypatch.setattr("sys.stdin", io.StringIO(raw))
    assert cli_main(["json", "-", "--rows", "2", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["rows_shown"] == 2

    bad = tmp_path / "bad.json"
    bad.write_text("{oops", encoding="utf-8")
    assert cli_main(["json", str(bad)]) == 1
    capsys.readouterr()


def test_ports_map_parsers_and_gpu_probe(tmp_path: Path, monkeypatch, capsys) -> None:
    from bag_of_tricks import ports_map

    ss_sample = (
        "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:PortProcess\n"
        'tcp   LISTEN 0      128          127.0.0.1:8080       0.0.0.0:*users:(("python3",pid=4242,fd=3))\n'
        "tcp   LISTEN 0      128              [::1]:22            [::]:*\n"
        "tcp   ESTAB  0      0            127.0.0.1:5000     127.0.0.1:8080\n"
        "udp   UNCONN 0      0              0.0.0.0:5353       0.0.0.0:*\n"
    )
    ss_ports = ports_map.parse_ss_output(ss_sample)
    assert len(ss_ports) == 2
    assert ss_ports[0] == {"addr": "::1", "port": 22, "pid": None, "process": ""}
    assert ss_ports[1] == {"addr": "127.0.0.1", "port": 8080, "pid": 4242, "process": "python3"}

    proc_v4 = (
        "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 9999\n"
        "   1: 0100007F:1F91 0100007F:9999 01 00000000:00000000 00:00000000 00000000  1000        0 8888\n"
    )
    p4 = ports_map.parse_proc_net_tcp(proc_v4, is_v6=False, inodes={"9999": (123, "demo-srv")})
    assert p4 == [{"addr": "127.0.0.1", "port": 8080, "pid": 123, "process": "demo-srv"}]

    proc_v6 = (
        "  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        "   0: 00000000000000000000000001000000:0016 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 7777\n"
    )
    p6 = ports_map.parse_proc_net_tcp(proc_v6, is_v6=True)
    assert p6 == [{"addr": "::1", "port": 22, "pid": None, "process": ""}]

    ps_sample = (
        "    PID %CPU %MEM     ELAPSED COMMAND\n"
        "      1  0.0  0.0       01:00 systemd\n"
        "     10 55.0  0.0       01:00 kworker/u16:0\n"
        "    200 12.5  3.1       02:10 python3\n"
        "    201  0.1  0.5       05:00 ffmpeg\n"
        "    202  9.0  1.0       00:01 ps\n"
    )
    procs = ports_map.parse_ps_output(ps_sample, top=2)
    assert [p["comm"] for p in procs] == ["python3", "ffmpeg"]

    monkeypatch.setattr(ports_map, "list_listening_ports", lambda: (ss_ports, "ss"))
    monkeypatch.setattr(ports_map, "list_top_processes", lambda top=6: procs[:top])
    monkeypatch.setattr(ports_map, "probe_gpus", lambda: [{"vendor": "amd", "name": "card0", "busy_pct": 42}])
    assert cli_main(["ports", "--top", "2", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ports_source"] == "ss"
    assert len(out["ports"]) == 2
    assert len(out["processes"]) == 2
    assert out["gpus"][0]["busy_pct"] == 42


def test_media_card_h264_level_checks_and_fallbacks(tmp_path: Path, monkeypatch, capsys) -> None:
    import shutil
    from bag_of_tricks import media_card

    # Exact H.264 Annex A Table A-1 profile multipliers relative to High (L4.0 High = 25.0 Mbps)
    high_ok = media_card.check_h264_level_bitrate("h264", "High", 40, "24000000")
    assert high_ok["status"] == "OK" and high_ok["cap_mbps"] == 25.0

    high_fail = media_card.check_h264_level_bitrate("h264", "High", 40, "57000000")
    assert high_fail["status"] == "FAIL" and high_fail["cap_mbps"] == 25.0 and high_fail["multiplier"] == 1.0

    high10_ok = media_card.check_h264_level_bitrate("h264", "High 10", 40, "57000000")
    assert high10_ok["status"] == "OK" and high10_ok["cap_mbps"] == 60.0 and high10_ok["multiplier"] == 2.4

    high10_fail = media_card.check_h264_level_bitrate("h264", "High 10", 40, "65000000")
    assert high10_fail["status"] == "FAIL" and high10_fail["cap_mbps"] == 60.0

    hi422_ok = media_card.check_h264_level_bitrate("h264", "High 4:2:2", 40, "75000000")
    assert hi422_ok["status"] == "OK" and hi422_ok["cap_mbps"] == 80.0 and hi422_ok["multiplier"] == 3.2

    hi444_fail = media_card.check_h264_level_bitrate("h264", "High 4:4:4 Predictive", 40, "85000000")
    assert hi444_fail["status"] == "FAIL" and hi444_fail["cap_mbps"] == 80.0

    main_fail = media_card.check_h264_level_bitrate("h264", "Main", 40, "21000000")
    assert main_fail["status"] == "FAIL" and main_fail["cap_mbps"] == 20.0 and main_fail["multiplier"] == 0.8

    base_ok = media_card.check_h264_level_bitrate("h264", "Constrained Baseline", 40, "19000000")
    assert base_ok["status"] == "OK" and base_ok["cap_mbps"] == 20.0

    # level=-99 and non-digit bit_rate safety guards
    unk_lvl = media_card.check_h264_level_bitrate("h264", "High", -99, "57000000")
    assert unk_lvl["checked"] is False and unk_lvl["status"] == "N/A"

    bad_br = media_card.check_h264_level_bitrate("h264", "High", 40, "N/A")
    assert bad_br["checked"] is False and bad_br["status"] == "N/A" and bad_br["bitrate_mbps"] is None

    # Container-only bitrate fallback over cap -> WARN (never FAIL)
    cont_warn = media_card.check_h264_level_bitrate("h264", "High", 40, "57000000", bitrate_source="container")
    assert cont_warn["status"] == "WARN" and "container" in cont_warn["note"]

    # 4-line card parsing: container fallback + VFR + audio + subs
    dummy = tmp_path / "clip.mkv"
    dummy.write_bytes(b"fake")
    probe = {
        "format": {"duration": "83.4", "size": str(10 * 1024 * 1024), "bit_rate": "57000000"},
        "streams": [
            {
                "codec_type": "video",
                "codec_name": "h264",
                "profile": "High",
                "level": 40,
                "width": 1920,
                "height": 1080,
                "avg_frame_rate": "24000/1001",
                "r_frame_rate": "30/1",
                "bit_rate": "N/A",
                "color_space": "bt709",
                "color_primaries": "bt709",
                "color_transfer": "bt709",
                "pix_fmt": "yuv420p",
            },
            {"codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000"},
            {"codec_type": "subtitle", "tags": {"language": "eng"}},
            {"codec_type": "subtitle", "tags": {"language": "spa"}},
        ],
    }
    card = media_card.parse_ffprobe_card(dummy, probe)
    lines = card["text"].strip().splitlines()
    assert len(lines) == 4
    assert "VFR" in lines[0] and "WARN" in lines[0] and "[container]" in lines[0]
    assert "bt709/bt709/bt709" in lines[1] and "10.00 MB" in lines[1]
    assert "aac 2ch 48000 Hz" in lines[2]
    assert "eng, spa" in lines[3]

    # Graceful error when ffprobe missing
    monkeypatch.setattr(shutil, "which", lambda name: None)
    miss = media_card.inspect_media(dummy)
    assert "ffprobe not found" in miss["error"]

    # CLI returns non-zero on missing file
    assert cli_main(["media", str(tmp_path / "nope.mp4"), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert "not found" in out["error"]


def test_ctx_pack_ocr_regressions(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    from bag_of_tricks import ctx_pack

    # 1. MAKE_TARGET_RE ignores :=, ::=, +=, ?= assignments
    mk = (
        "test := run_it\n"
        "build ::= make_it\n"
        "check += extra\n"
        "lint ?= ruff\n"
        "test:\n\techo ok\n"
    )
    assert ctx_pack.MAKE_TARGET_RE.findall(mk) == ["test"]

    # 2. Missing tests/ dir with setup.cfg (no pytest section) must NOT report pytest
    no_tests = tmp_path / "no-tests"
    no_tests.mkdir()
    (no_tests / "setup.cfg").write_text("[flake8]\nmax-line-length = 100\n", encoding="utf-8")
    assert "pytest" not in ctx_pack.detect_test_commands(no_tests)

    # pyproject.toml without pytest config still checks pytest.ini / setup.cfg
    with_ini = tmp_path / "with-ini"
    with_ini.mkdir()
    (with_ini / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (with_ini / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8")
    assert "pytest" in ctx_pack.detect_test_commands(with_ini)

    # 3. Ignored files (!!) do not increment dirty_count; git log failure does not drop branch/status
    repo = tmp_path / "ctx-ignored"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True, capture_output=True)
    (repo / "README.md").write_text("x" * (ctx_pack.MAX_README_BYTES + 200_000) + "\nAFTER_CAP\n", encoding="utf-8")
    (repo / "app.py").write_text("def ok(): return 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    excerpt = ctx_pack._extract_readme_excerpt(repo, max_chars=200)
    assert "AFTER_CAP" not in excerpt and len(excerpt) <= 200

    orig_run_git = ctx_pack._run_git

    def _fake_git(r: Path, args: list[str], *, text: bool = True, timeout: int = 8):
        if args[:2] == ["status", "--porcelain=v1"]:
            return subprocess.CompletedProcess(
                args, 0, stdout=b"!! ignored.log\x00?? new.py\x00 M app.py\x00", stderr=b""
            )
        if args[:1] == ["log"]:
            raise subprocess.TimeoutExpired(args, timeout)
        return orig_run_git(r, args, text=text, timeout=timeout)

    monkeypatch.setattr(ctx_pack, "_run_git", _fake_git)
    info = ctx_pack._git_info(repo)
    assert info["is_git"] is True
    assert info["branch"] == "main"
    assert info["dirty_count"] == 1
    assert info["untracked_count"] == 1
    assert all("ignored.log" not in p for p in info["changed_paths"])
    assert info["recent_commits"] == []

    # 4. Tight max_chars never overflows by trailing newline
    monkeypatch.setattr(ctx_pack, "_run_git", orig_run_git)
    for limit in (0, 1, 10, 24, 60, 120):
        res = ctx_pack.build_context_pack(repo, max_chars=limit, cache_dir=tmp_path / "cache")
        assert len(res["text"]) <= limit


def test_diff_smart_ocr_regressions(tmp_path: Path) -> None:
    from bag_of_tricks.diff_smart import _build_symbol_index, _enclosing_symbol, summarize_raw_diff

    # Whitespace-only diff returns raw_tokens == 0
    ws = summarize_raw_diff("   \n\t\n", tmp_path)
    assert ws["raw_tokens"] == 0

    # Binary patch detection
    bin_diff = (
        "diff --git a/blob.bin b/blob.bin\n"
        "Binary patch\n"
        "literal 4\n"
        "LcmV+b00001\n"
    )
    bin_res = summarize_raw_diff(bin_diff, tmp_path)
    assert bin_res["files_changed"] == 0
    assert bin_res["skipped_files"] == [{"file": "blob.bin", "reason": "binary"}]

    # Nested symbol lookup via bisect (method wins over class, class wins in gap)
    syms = [
        {"name": "Box", "start": 1, "end": 20},
        {"name": "Box.first", "start": 2, "end": 5},
        {"name": "Box.second", "start": 8, "end": 12},
    ]
    idx = _build_symbol_index(syms)
    assert _enclosing_symbol(syms, 3, index=idx) == "Box.first"
    assert _enclosing_symbol(syms, 6, index=idx) == "Box"
    assert _enclosing_symbol(syms, 10, index=idx) == "Box.second"
    assert _enclosing_symbol(syms, 25, index=idx) is None

    # Hunk lines starting with --- / +++ are counted, and a deletion belongs to the
    # symbol at its place in the new file: new line 6 is inside beta
    (tmp_path / "sample.py").write_text(
        "def alpha():\n"
        "    a = 1\n"
        "    b = 2\n"
        "    c = 3\n"
        "def beta():\n"
        "    x = 1\n"
        "    y = 2\n"
        "    z = 3\n",
        encoding="utf-8",
    )
    raw = (
        "diff --git a/sample.py b/sample.py\n"
        "--- a/sample.py\n"
        "+++ b/sample.py\n"
        "@@ -2,1 +6,2 @@\n"
        "---- old divider\n"
        "++++ new divider\n"
        "++++ second divider\n"
    )
    res = summarize_raw_diff(raw, tmp_path, max_tokens=500)
    by_sym = {s["symbol"]: (s["added"], s["removed"]) for s in res["symbols"]}
    assert by_sym == {"beta": (2, 1)}

    # Header-aware truncation keeps `#` summary header lines intact
    long_diff = (
        raw
        + "diff --git a/pad.txt b/pad.txt\n"
        + "--- a/pad.txt\n"
        + "+++ b/pad.txt\n"
        + "@@ -0,0 +1,80 @@\n"
        + ("+padding line\n" * 80)
    )
    capped = summarize_raw_diff(long_diff, tmp_path, max_tokens=60)
    assert capped["truncated"] is True
    assert "#   sample.py: beta (+2/-1)" in capped["text"]
    assert "sample.py: alpha" not in capped["text"]


def test_json_peek_ocr_regressions() -> None:
    from bag_of_tricks.json_peek import _fmt_cell, peek_json

    # Nested union types must not be corrupted by splitting on '|'
    nested = peek_json(json.dumps([{"x": [1, "a"]}, {"x": None}]))
    assert "array[2]<int|str>|null" in nested["schema"]

    # _fmt_cell guards max_len <= 3 against negative slicing
    assert _fmt_cell("abcdef", max_len=3) == "abc"
    assert _fmt_cell("abcdef", max_len=2) == "ab"
    assert _fmt_cell("abcdef", max_len=0) == ""

    # Empty dict rows produce no empty header/separator lines
    empty_rows = peek_json(json.dumps([{}, {}]))
    assert empty_rows["columns"] == []
    assert " | " not in empty_rows["text"]
    assert "---" not in empty_rows["text"]

    # Header column names sanitize '|'
    pipe_hdr = peek_json(json.dumps([{"a|b": "x|y"}]))
    lines = pipe_hdr["text"].splitlines()
    assert "a/b" in lines[3]
    assert "a|b" not in lines[3]
    assert "x/y" in lines[5]


def test_ports_map_ocr_regressions() -> None:
    from bag_of_tricks import ports_map

    # Multi-user / nested ss output + (addr, port) dedup preferring entry with process/pid
    ss_txt = (
        "Netid State  Recv-Q Send-Q Local Address:Port  Peer Address:PortProcess\n"
        "tcp   LISTEN 0      128          127.0.0.1:8080       0.0.0.0:*\n"
        'tcp   LISTEN 0      128          127.0.0.1:8080       0.0.0.0:* users:(("nginx",pid=101,fd=6),("nginx",pid=102,fd=6))\n'
        'tcp   LISTEN 0      128          127.0.0.1:9090       0.0.0.0:* users:((("app",fd=5,pid=303)))\n'
    )
    parsed = ports_map.parse_ss_output(ss_txt)
    assert parsed == [
        {"addr": "127.0.0.1", "port": 8080, "pid": 101, "process": "nginx"},
        {"addr": "127.0.0.1", "port": 9090, "pid": 303, "process": "app"},
    ]

    # Invalid hex length / chars return <?><hex>
    assert ports_map._decode_proc_hex_addr("ABCD", is_v6=False) == "<?>ABCD"
    assert ports_map._decode_proc_hex_addr("ZZZZZZZZ", is_v6=False) == "<?>ZZZZZZZZ"

    # Empty target_inodes returns immediately
    assert ports_map._inode_to_proc(set()) == {}

    # ps epsilon filters < 0.05 CPU and < 0.05 MEM
    ps_txt = (
        "    PID %CPU %MEM     ELAPSED COMMAND\n"
        "    100 0.04 0.04       01:00 idle-ish\n"
        "    101 0.05 0.00       01:00 active-cpu\n"
    )
    assert [p["comm"] for p in ports_map.parse_ps_output(ps_txt)] == ["active-cpu"]


def test_media_card_ocr_regressions(tmp_path: Path, monkeypatch) -> None:
    import shutil
    import subprocess
    from bag_of_tricks import media_card

    # Suffixed bitrates
    assert media_card._parse_bitrate_bps("1000k") == 1_000_000
    assert media_card._parse_bitrate_bps("12M") == 12_000_000
    assert media_card._parse_bitrate_bps("25.5Mbps") == 25_500_000
    assert media_card._parse_bitrate_bps("N/A") is None
    assert media_card.check_h264_level_bitrate("h264", "High", 40, "12M")["status"] == "OK"
    assert media_card.check_h264_level_bitrate("h264", "High", 40, "30M")["status"] == "FAIL"

    # Duration >= 100h and rounding rollover
    assert media_card._fmt_duration(360005.2) == "100:00:05.2"
    assert media_card._fmt_duration(3599.96) == "01:00:00.0"

    # Unknown level formatting & no-video stream card
    assert media_card._fmt_level(-99) == "unknown"
    dummy = tmp_path / "audio_only.m4a"
    dummy.write_bytes(b"fake")
    audio_card = media_card.parse_ffprobe_card(
        dummy,
        {"format": {"duration": "12.0"}, "streams": [{"codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000"}]},
    )
    assert audio_card["h264_check"]["status"] == "N/A"
    assert "no-video" in audio_card["text"]
    assert "High@L?" not in audio_card["text"]

    unk_lvl_card = media_card.parse_ffprobe_card(
        dummy,
        {"format": {"duration": "5.0"}, "streams": [{"codec_type": "video", "codec_name": "h264", "profile": "High", "level": -99}]},
    )
    assert "h264 High |" in unk_lvl_card["text"]
    assert "High@" not in unk_lvl_card["text"]

    # generate_contact_sheet caps fps_val at 30.0 for short clips
    seen_cmds: list[list[str]] = []

    def _fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        if write_output:
            Path(cmd[-1]).write_bytes(b"img")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    write_output = True
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(subprocess, "run", _fake_run)
    ok, _ = media_card.generate_contact_sheet(dummy, tmp_path / "sheet.jpg", 0.1)
    assert ok is True

    # exit 0 with no image written is a failure, and a stale image is removed first
    write_output = False
    stale = tmp_path / "crop.jpg"
    stale.write_bytes(b"old")
    ok, why = media_card.generate_center_crop(dummy, stale, 5.0, at_sec=99.0)
    assert ok is False and "no image" in why
    assert not stale.exists()
    assert "fps=30.000000," in seen_cmds[0][seen_cmds[0].index("-vf") + 1]

    # inspect_media preserves BOTH sheet and crop errors
    def _fail_ff(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(
                cmd, 0, stdout=json.dumps({"format": {"duration": "5.0"}, "streams": []}), stderr=""
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=f"{Path(cmd[-1]).name} boom")

    monkeypatch.setattr(subprocess, "run", _fail_ff)
    both = media_card.inspect_media(dummy, sheet_out=tmp_path / "s.jpg", crop_out=tmp_path / "c.png")
    assert "sheet failed:" in both["error"]
    assert "crop failed:" in both["error"]

    # Security: NUL byte rejected, directory rejected as non-file
    nul = media_card.inspect_media(Path("bad\x00path.mp4"))
    assert "Invalid path" in nul["error"]
    adir = media_card.inspect_media(tmp_path)
    assert "Not a file" in adir["error"]


def test_ocr_checked_batch2_regressions(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess
    from bag_of_tricks import fts_store, guard, hooks_doctor
    from bag_of_tricks.repo_map import install_git_hooks
    from bag_of_tricks.secret_scrub import scrub_directory

    # 1. Empty / non-shebang pre-commit & post-commit hook shebang insertion
    from bag_of_tricks.repo_map import add_hook_snippet

    hk = tmp_path / "hk"
    hk.write_text("", encoding="utf-8")
    assert add_hook_snippet(hk, "# mark", "# mark\necho check\n") == (True, None)
    pre_empty = hk.read_text(encoding="utf-8")
    assert pre_empty.startswith("#!/usr/bin/env bash\n")
    assert "echo check" in pre_empty

    hk.write_text("echo existing\n", encoding="utf-8")
    assert add_hook_snippet(hk, "# mark", "# mark\necho check\n") == (True, None)
    pre_noshebang = hk.read_text(encoding="utf-8")
    assert pre_noshebang.startswith("#!/usr/bin/env bash\n")
    assert pre_noshebang.index("echo check") < pre_noshebang.index("echo existing")
    assert add_hook_snippet(hk, "# mark", "# mark\necho check\n") == (False, None)  # idempotent

    hook_repo = tmp_path / "empty-hooks-repo"
    (hook_repo / ".git" / "hooks").mkdir(parents=True)
    (hook_repo / ".git" / "hooks" / "pre-commit").write_text("", encoding="utf-8")
    (hook_repo / ".git" / "hooks" / "post-commit").write_text("   \n", encoding="utf-8")
    installed = hooks_doctor.install_all_hooks(hook_repo)
    assert set(installed) == {"pre-commit", "post-commit", "post-merge"}
    assert (hook_repo / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8").startswith("#!/usr/bin/env bash\n")
    assert (hook_repo / ".git" / "hooks" / "post-commit").read_text(encoding="utf-8").startswith("#!/usr/bin/env bash\n")

    noshebang_repo = tmp_path / "noshebang-post-repo"
    (noshebang_repo / ".git" / "hooks").mkdir(parents=True)
    (noshebang_repo / ".git" / "hooks" / "post-commit").write_text("echo post\n", encoding="utf-8")
    install_git_hooks(noshebang_repo)
    post_txt = (noshebang_repo / ".git" / "hooks" / "post-commit").read_text(encoding="utf-8")
    assert post_txt.startswith("#!/usr/bin/env bash\n")
    assert "echo post" in post_txt

    # 2. _inspect_index includes "path" on missing and corrupt files
    missing_idx = tmp_path / "missing.json"
    miss_rep = hooks_doctor._inspect_index(missing_idx, 3600)
    assert miss_rep["exists"] is False
    assert miss_rep["path"] == str(missing_idx)

    corrupt_idx = tmp_path / "corrupt.json"
    corrupt_idx.write_text("{not valid json", encoding="utf-8")
    corr_rep = hooks_doctor._inspect_index(corrupt_idx, 3600)
    assert corr_rep["corrupt"] is True
    assert corr_rep["path"] == str(corrupt_idx)

    # 3 & 4. FTS5 reserved-word query ("not") + query_tools_fts danger_only with limit
    if fts_store.fts5_available():
        assert fts_store._fts_query(["not", "and", "or"]) == '"not"* OR "and"* OR "or"*'
        fts_cache = tmp_path / "fts-cache"
        tools_payload = []
        # 12 high-BM25 tools that match SQL LIKE '% a b %' via ["a", "b"], but fail exact Python filter for "a b"
        for i in range(12):
            tools_payload.append({
                "name": f" decoy_not_{i}.py",
                "description": "not a real match not not not",
                "keywords": "not",
                "src": "cli",
                "danger": ["a", "b"],
            })
        # 4 tools with exact "a b" danger tag and lower BM25 score
        for i in range(4):
            tools_payload.append({
                "name": f"real_{i}.py",
                "description": "helper script that does not fail",
                "keywords": "helper",
                "src": "cli",
                "danger": ["a b"],
            })
        assert fts_store.rebuild_fts(tools=tools_payload, cache_dir=fts_cache) is True

        not_hits = fts_store.query_tools_fts(["not"], limit=5, cache_dir=fts_cache)
        assert not_hits is not None and len(not_hits) == 5

        danger_hits = fts_store.query_tools_fts(["not"], danger_only="a b", limit=2, cache_dir=fts_cache)
        assert danger_hits is not None
        assert len(danger_hits) == 2
        assert all("a b" in h["danger"] for h in danger_hits)

    # 5. secret_scrub staged blob read from a subdirectory + --staged --clean-junk notice
    subrepo = tmp_path / "subrepo"
    subdir = subrepo / "nested" / "pkg"
    subdir.mkdir(parents=True)
    subprocess.run(["git", "-C", str(subrepo), "init"], check=True, capture_output=True)
    fake_tok = "ghp_" + "m1n2o3p4q5" * 3
    (subdir / "leak.py").write_text(f'TOKEN = "{fake_tok}"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(subrepo), "add", "nested/pkg/leak.py"], check=True, capture_output=True)

    sub_rep = scrub_directory(subdir, staged=True)
    assert sub_rep["clean"] is False
    assert sub_rep["files_scanned"] == 1
    assert sub_rep["secret_hits"][0]["file"] == "leak.py"
    assert sub_rep["secret_hits"][0]["rule"] == "github-token"

    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / "cli-cache"))
    capsys.readouterr()
    rc = cli_main(["scrub", "--staged", "--clean-junk", str(subdir)])
    captured = capsys.readouterr()
    assert rc == 2
    assert "--clean-junk is skipped in --staged mode" in captured.err

    # 6. guard._mem_avail_mb returns None on non-Linux
    monkeypatch.setattr(guard.platform, "system", lambda: "Darwin")
    assert guard._mem_avail_mb() is None


def test_slicer_handles_function_expressions_template_literals_and_block_comments(tmp_path: Path) -> None:
    from bag_of_tricks.slicer import list_symbols, slice_symbol
    from bag_of_tricks.syms_scan import JS_FUNC_RE

    # Verify group capture stays clean on function expressions
    m = JS_FUNC_RE.match("export const handler = async function(req) {")
    assert m is not None and next(g for g in m.groups() if g) == "handler"

    js = tmp_path / "service.js"
    js.write_text(
        "const handler = async function(req) {\n"
        "  const tpl = `line 1 ${req.id}\n"
        "  unmatched } brace in template\n"
        "  escaped \\` and /* not comment */\n"
        "  line 3`;\n"
        "  return tpl;\n"
        "};\n"
        "\n"
        "let streamItems = function* namedGen(items) {\n"
        "  /* single-line } { */\n"
        "  /*\n"
        "    } {\n"
        "    }\n"
        "  */\n"
        "  for (const item of items) {\n"
        "    yield item;\n"
        "  }\n"
        "};\n"
        "\n"
        "var legacyHelper = function(x) {\n"
        "  return x + 1;\n"
        "};\n",
        encoding="utf-8",
    )

    syms = {s["name"]: s for s in list_symbols(js)}
    assert set(syms) == {"handler", "streamItems", "legacyHelper"}
    assert syms["handler"]["start"] == 1
    assert syms["handler"]["end"] == 7
    assert syms["streamItems"]["start"] == 9
    assert syms["streamItems"]["end"] == 18
    assert syms["legacyHelper"]["start"] == 20
    assert syms["legacyHelper"]["end"] == 22

    sl_handler = slice_symbol(js, "handler")
    assert sl_handler["found"] is True
    assert sl_handler["end_line"] == 7
    assert "return tpl;" in sl_handler["text"]
    assert "streamItems" not in sl_handler["text"]

    sl_stream = slice_symbol(js, "streamItems")
    assert sl_stream["found"] is True
    assert sl_stream["end_line"] == 18
    assert "yield item;" in sl_stream["text"]
    assert "legacyHelper" not in sl_stream["text"]



def test_map_single_file_lists_every_public_def(tmp_path, capsys):
    script = tmp_path / "tool.py"
    script.write_text('"""One-line doc."""\n' + "".join(f"def fn{i}(a):\n    return a\n" for i in range(20)), encoding="utf-8")
    assert cli_main(["map", str(script)]) == 0
    out = capsys.readouterr().out
    assert "tool.py" in out and "doc: One-line doc." in out
    assert "fn0(a)" in out and "fn19(a)" in out  # no 12-def cap on a single file
    assert not list(tmp_path.glob("*.map"))

    assert cli_main(["map", str(tmp_path / "missing")]) == 2
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert cli_main(["map", str(tmp_path / "notes.txt")]) == 2


def _grep_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text(
        "import os\n\n\nclass Box:\n    def open_lid(self):\n        return 'needle here'\n\n\ndef other():\n    return 'needle again'\n",
        encoding="utf-8",
    )
    (root / "data.txt").write_text("needle in data\n" * 9, encoding="utf-8")
    for i in range(3):
        (root / f"copy{i}.html").write_text("<p>" + "x" * 300 + " needle dup " + "y" * 300 + "</p>\n", encoding="utf-8")
    (root / ".env").write_text("TOKEN=needle-secret\n", encoding="utf-8")
    (root / "id_rsa.key").write_text("needle private\n", encoding="utf-8")
    return root


def test_grep_groups_caps_tags_symbols_and_skips_secrets(tmp_path):
    import pytest

    from bag_of_tricks.grep_compact import MAX_LINE, compact_grep

    root = _grep_tree(tmp_path)
    for engine in ("auto", "python"):
        res = compact_grep("needle", root, per_file=4, engine=engine)
        text = res["text"]
        assert "needle-secret" not in text and "needle private" not in text
        assert res["files"][0]["file"] == str(Path("pkg") / "mod.py")  # source before data
        assert [ln.get("in") for ln in res["files"][0]["lines"]] == ["Box.open_lid", "other"]
        assert "+5 more" in text  # data.txt: 9 hits, 4 shown
        assert "+2 files repeating lines shown above" in text
        assert all(len(ln["text"]) <= MAX_LINE and "needle" in ln["text"] for f in res["files"] for ln in f["lines"])
        assert res["total_hits"] == 14 and res["total_files"] == 5

    assert compact_grep("a.b", root, fixed=True)["total_hits"] == 0
    assert compact_grep("NEEDLE", root, ignore_case=True, globs=["*.py"])["total_files"] == 1
    assert compact_grep("needle", root / "pkg" / "mod.py")["total_hits"] == 2
    with pytest.raises(ValueError):
        compact_grep("(", root)
    with pytest.raises(FileNotFoundError):
        compact_grep("x", root / "nope")


def test_grep_cli_exit_codes(tmp_path, capsys):
    root = _grep_tree(tmp_path)
    assert cli_main(["grep", "needle", str(root), "-n", "3"]) == 0
    assert "(showing 3)" in capsys.readouterr().out
    assert cli_main(["grep", "absent-text", str(root)]) == 1
    assert cli_main(["grep", "(", str(root)]) == 2
    assert cli_main(["grep", "x", str(root / "nope")]) == 2


def test_guard_vram_probe_and_watchdog(tmp_path: Path) -> None:
    import json, sys, time
    from bag_of_tricks.guard import check_probe_file, run_guarded, vram_stats_mb

    # 1. Missing probe blocks with exit 126
    probe_file = tmp_path / "probe.json"
    ok, why = check_probe_file(probe_file)
    assert not ok and "missing" in why
    rc = run_guarded([sys.executable, "-c", "print('should-not-run')"],
                     lock_name="gpu_test_probe", lock_dir=tmp_path,
                     require_probe=probe_file, nice_level=None, idle_io=False)
    assert rc == 126

    # 2. Passing probe allows execution
    probe_file.write_text(json.dumps({"ok": True, "at": time.time()}))
    rc = run_guarded([sys.executable, "-c", "print('ok')"],
                     lock_name="gpu_test_probe", lock_dir=tmp_path,
                     require_probe=probe_file, nice_level=None, idle_io=False)
    assert rc == 0

    # 3. Simulated PCIe bus drop (0xffffffff config) detected as lost
    drm = tmp_path / "drm"
    dev = drm / "card2" / "device"
    dev.mkdir(parents=True)
    (dev / "config").write_bytes(b"\xff\xff\xff\xff")
    (dev / "mem_info_vram_total").write_text(str(4 * 1024 * 1024 * 1024))
    (dev / "mem_info_vram_used").write_text("0")
    st = vram_stats_mb(drm)
    assert st["lost"] is True and st["found"] is False

    # 4. Stall watchdog kills a hung child group and releases lock
    t0 = time.monotonic()
    rc = run_guarded([sys.executable, "-c", "import time; time.sleep(30)"],
                     lock_name="gpu_test_stall", lock_dir=tmp_path,
                     stall_timeout_sec=0.4, kill_grace_sec=0.2,
                     nice_level=None, idle_io=False)
    assert rc == 124 and (time.monotonic() - t0) < 5.0
