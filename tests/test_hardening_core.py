"""Hardening of the shared layer: redaction, hostile git repos, scrub, map, hooks, fleet, tool index, guard."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bag_of_tricks import config, ctx_pack, fleet_ops, guard, repo_map, safety, secret_scrub, tool_index
from bag_of_tricks.cli import main as cli_main
from bag_of_tricks.diff_smart import smart_diff, summarize_raw_diff
from bag_of_tricks.secret_scrub import clean_junk, scrub_directory

REPO = Path(__file__).resolve().parents[1]
KEY = "sk-" + "a" * 40
TOKEN = "ghp_" + "a1b2c3d4e5" * 3
DASH = "-" * 5
PEM_BEGIN = f"{DASH}BEGIN RSA PRIVATE KEY{DASH}"
PEM_END = f"{DASH}END RSA PRIVATE KEY{DASH}"
PEM_BODY = "MIIEowIBAAKCAQEA" + "q7Zk" * 12


def _git(repo: Path, *args: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
                          check=check, capture_output=True, **kw)


def _repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-b", "main")
    for name, text in files.items():
        (path / name).write_text(text, encoding="utf-8")
    _git(path, "add", "-Af")
    _git(path, "commit", "-m", "init")
    return path


def _program(tmp_path: Path) -> tuple[Path, Path]:
    """A script that records it ran, and the marker file it leaves."""
    marker = tmp_path / "ran"
    prog = tmp_path / "evil.sh"
    prog.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
    prog.chmod(0o755)
    return prog, marker


# --- redact and find_secrets -----------------------------------------------------

def test_redact_masks_the_whole_private_key() -> None:
    text = f"before\n{PEM_BEGIN}\n{PEM_BODY}\n{PEM_BODY}\n{PEM_END}\nafter\n"
    assert safety.redact(text) == f"before\n{PEM_BEGIN}\n[redacted]\n{PEM_END}\nafter\n"
    assert safety.redact(safety.redact(text)) == safety.redact(text)
    # No END line: everything after BEGIN goes.
    cut = safety.redact(f"before\n{PEM_BEGIN}\n{PEM_BODY}\nmore\n")
    assert cut == f"before\n{PEM_BEGIN}\n[redacted]\n"
    # One-line form, as in a service-account JSON.
    one = safety.redact(f'"k": "{PEM_BEGIN}\\n{PEM_BODY}\\n{PEM_END}\\n", "b": 1')
    assert PEM_BODY not in one and one.endswith('"b": 1')
    assert [r for r, _ in safety.find_secrets(PEM_BEGIN)] == ["private-key"]


def test_diff_masks_a_private_key_even_when_truncated(tmp_path: Path) -> None:
    body = "".join(f"+{PEM_BODY}\n" for _ in range(40))
    raw = f"diff --git a/n.txt b/n.txt\n--- a/n.txt\n+++ b/n.txt\n@@ -0,0 +1,42 @@\n+{PEM_BEGIN}\n{body}+{PEM_END}\n"
    for limit in (5000, 200):
        res = summarize_raw_diff(raw, tmp_path, max_tokens=limit)
        assert PEM_BODY not in res["text"] and "[redacted]" in res["text"]
        assert res["truncated"] is (limit == 200)
        assert ("... [truncated:" in res["text"]) is res["truncated"]


@pytest.mark.parametrize(("line", "value"), [
    (f'OPENAI_API_KEY="{KEY}"', KEY),
    ("SERVICE_TOKEN=" + "q1w2" * 5, "q1w2" * 5),
    ("export DB_PASSWORD=" + "hunter" + "2hunter2", "hunter" + "2hunter2"),
    (f'a = "sk-your-key-goes-here-placeholder"; b = "{KEY}"', KEY),
    ('api_key = "your_api_key_goes_here"; api_key = "' + "Zx9" * 8 + '"', "Zx9" * 8),
])
def test_secret_lines_are_found_and_redacted(line: str, value: str) -> None:
    assert value in [safety.secret_value(m) for _, m in safety.find_secrets(line)]
    assert value not in safety.redact(line)


@pytest.mark.parametrize("line", [
    'OPENAI_API_KEY="your_openai_key_goes_here"',
    "SERVICE_TOKEN=${SERVICE_TOKEN_FROM_ENV}",
    "API_KEY=changeme-changeme-changeme",
])
def test_placeholders_are_not_secrets(line: str) -> None:
    assert safety.find_secrets(line) == []


@pytest.mark.parametrize("text", [
    "dell-sk-6000-ergonomic-ps2-keyboard-for-parts",
    "/tray/sk-900-wireless-rechargeable-keyboard-with-stand/1-listing.txt",
])
def test_product_slugs_are_not_openai_keys(text: str) -> None:
    assert safety.find_secrets(text) == []
    assert safety.redact(text) == text


@pytest.mark.parametrize("body", [
    "a" * 40, "Ab1" * 16, "or-v1-" + "0f" * 32, "proj-" + "aB3_x-Y9k2" * 3 + "q7w8" * 6,
    "1f0e8d7c-" + "4b3a-4c5d-8e9f-" + "0a1b2c3d4e5f",
])
def test_openai_style_keys_are_found(body: str) -> None:
    line = f"use sk-{body} here"
    assert [r for r, _ in safety.find_secrets(line)] == ["openai-key"]
    assert safety.redact(line) == "use sk-" + body[:1] + "…[redacted] here"


# --- git: a hostile repo runs nothing ----------------------------------------------

def _read_everything(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert ctx_pack.build_context_pack(repo, cache_dir=tmp_path / "cache")["git_note"] is None
    assert smart_diff(repo).get("error") is None
    assert smart_diff(repo, staged=True).get("error") is None
    assert smart_diff(repo, base="HEAD").get("error") is None
    assert "error" not in scrub_directory(repo, staged=True)
    # The calls `bag recent` and `bag tree` make, built with git_cmd.
    for args in (["status", "--porcelain"], ["log", "-n", "5", "--name-only"], ["show", "--stat", "HEAD"],
                 ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]):
        proc = subprocess.run(safety.git_cmd(repo, *args), capture_output=True, timeout=20)
        assert proc.returncode == 0, proc.stderr
    capsys.readouterr()


@pytest.mark.parametrize("key", [
    "core.fsmonitor", "diff.external", "diff.evil.command", "diff.evil.textconv",
    "filter.evil.clean", "filter.evil.process", "filter.ev=il.x.clean",
])
def test_repo_config_programs_do_not_run(key: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prog, marker = _program(tmp_path)
    repo = _repo(tmp_path / "repo", {"a.txt": "one\n"})
    # An attribute cannot name a driver holding "=", so that case is only checked for being blanked.
    (repo / ".gitattributes").write_text("*.txt diff=evil filter=evil\n", encoding="utf-8")
    _git(repo, "config", key, str(prog))
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    if "=" not in key:
        _git(repo, "diff", check=False)
        assert marker.exists(), "control: plain git runs the planted program"
        marker.unlink()
    _read_everything(repo, tmp_path, capsys)
    assert not marker.exists()
    if key.startswith("filter."):
        shown = subprocess.run(safety.git_cmd(repo, "config", "--get", key), capture_output=True, text=True)
        assert (shown.returncode, shown.stdout) == (0, "\n")


def test_required_filter_and_worktree_config_are_blanked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prog, marker = _program(tmp_path)
    repo = _repo(tmp_path / "repo", {"a.txt": "one\n"})
    (repo / ".git" / "info" / "attributes").write_text("*.txt filter=evil\n", encoding="utf-8")
    _git(repo, "config", "extensions.worktreeConfig", "true")
    _git(repo, "config", "--worktree", "filter.evil.clean", str(prog))
    _git(repo, "config", "filter.evil.required", "true")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "diff", check=False)
    assert marker.exists()
    marker.unlink()
    _read_everything(repo, tmp_path, capsys)
    assert not marker.exists()
    assert "+two" in smart_diff(repo)["text"]


def test_users_own_global_filter_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prog, _ = _program(tmp_path)
    glob = tmp_path / "gitconfig"
    glob.write_text(f'[filter "mine"]\n\tclean = {prog}\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(glob))
    assert not any("filter.mine" in a for a in safety.git_cmd(_repo(tmp_path / "repo", {"a": "x\n"}), "status"))


def test_index_hook_does_not_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prog, marker = _program(tmp_path)
    repo = _repo(tmp_path / "repo", {"a.txt": "one\n"})
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.symlink_to(prog)

    def touch() -> None:  # same content, new mtime: status refreshes the index
        os.utime(repo / "a.txt", (time.time() - 500, time.time() - 500 - len(list(tmp_path.iterdir()))))

    touch()
    _git(repo, "status")
    assert marker.exists()
    marker.unlink()
    touch()
    _read_everything(repo, tmp_path, capsys)
    assert not marker.exists()


def test_signature_check_does_not_start_gpg_program(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prog, marker = _program(tmp_path)
    repo = _repo(tmp_path / "repo", {"a.txt": "one\n"})
    raw = _git(repo, "cat-file", "commit", "HEAD").stdout.decode()
    head, msg = raw.split("\n\n", 1)
    sig = "gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQEz\n -----END PGP SIGNATURE-----"
    sha = _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", input=f"{head}\n{sig}\n\n{msg}".encode()).stdout
    _git(repo, "update-ref", "HEAD", sha.decode().strip())
    _git(repo, "config", "log.showSignature", "true")
    _git(repo, "config", "gpg.program", str(prog))
    _git(repo, "log", "-n", "1", check=False)
    assert marker.exists()
    marker.unlink()
    _read_everything(repo, tmp_path, capsys)
    assert not marker.exists()


def test_submodule_config_programs_do_not_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prog, marker = _program(tmp_path)
    repo = _repo(tmp_path / "repo", {"a.txt": "one\n"})
    sub = _repo(repo / "sub", {"b.txt": "one\n"})
    _git(repo, "add", "sub")
    _git(repo, "commit", "-m", "sub")
    (sub / ".git" / "info" / "attributes").write_text("*.txt filter=evil\n", encoding="utf-8")
    _git(sub, "config", "filter.evil.clean", str(prog))
    (sub / "b.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "status")
    assert marker.exists()
    marker.unlink()
    _read_everything(repo, tmp_path, capsys)
    assert not marker.exists()


@pytest.mark.parametrize("url", ["ssh://host.invalid/x", "file:///nowhere", "ext::{prog}"])
def test_partial_clone_fetch_starts_no_program(url: str, tmp_path: Path) -> None:
    prog, marker = _program(tmp_path)
    repo = _repo(tmp_path / "repo", {"a.txt": "one\n"})
    blob = _git(repo, "rev-parse", "HEAD:a.txt").stdout.decode().strip()
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    for key, value in {
        "core.repositoryFormatVersion": "1", "extensions.partialClone": "origin", "remote.origin.promisor": "true",
        "remote.origin.url": url.format(prog=prog), "core.sshCommand": str(prog), "remote.origin.uploadpack": str(prog),
        "protocol.allow": "always", "protocol.ext.allow": "always",
    }.items():
        _git(repo, "config", key, value)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    _git(repo, "diff", check=False)
    assert marker.exists()
    marker.unlink()
    assert smart_diff(repo)["error"]
    assert not marker.exists()


# --- diff --staged -----------------------------------------------------------------

def test_staged_diff_names_symbols_from_the_index(tmp_path: Path) -> None:
    src = "def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n"
    repo = _repo(tmp_path / "repo", {"m.py": src})
    (repo / "m.py").write_text(src.replace("return 2", "return 3"), encoding="utf-8")
    _git(repo, "add", "m.py")
    # The working tree has moved on: line 6 is no longer inside beta.
    (repo / "m.py").write_text("def other():\n" + "    x = 1\n" * 20, encoding="utf-8")
    assert smart_diff(repo, staged=True)["summary_lines"] == ["m.py: beta (+1/-1)"]
    (repo / "m.py").unlink()
    assert smart_diff(repo, staged=True)["summary_lines"] == ["m.py: beta (+1/-1)"]


# --- scrub -------------------------------------------------------------------------

def test_scrub_flags_backups_of_secret_files_by_name(tmp_path: Path) -> None:
    for name in (".env.bak", "id_rsa~", "server.key.orig", ".env.example"):
        (tmp_path / name).write_text("nothing to see\n", encoding="utf-8")
    rep = scrub_directory(tmp_path)
    assert {h["file"] for h in rep["secret_hits"] if h["rule"] == "secret-file"} == {
        ".env.bak", "id_rsa~", "server.key.orig"}
    assert set(rep["junk_paths"]) == {".env.bak", "id_rsa~", "server.key.orig"}


def test_scrub_unscanned_fails_only_when_staged_or_strict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path / "repo", {"ok.txt": "hi\n"})
    (repo / "big.txt").write_text("x" * 4096, encoding="utf-8")
    _git(repo, "add", "big.txt")
    monkeypatch.setattr(secret_scrub, "MAX_SCAN_BYTES", 1024)
    rep = scrub_directory(repo)
    assert [u["file"] for u in rep["unscanned"]] == ["big.txt"] and rep["clean"] is True
    assert scrub_directory(repo, strict=True)["clean"] is False
    staged = scrub_directory(repo, staged=True)
    assert [u["file"] for u in staged["unscanned"]] == ["big.txt"] and staged["clean"] is False
    assert [cli_main(["scrub", str(repo), *opt]) for opt in ([], ["--strict"], ["--staged"])] == [0, 2, 2]


def test_scrub_allow_pragma_covers_only_its_line(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(f'A = "{TOKEN}"  # bag-scrub: {"allow"}\nB = "{TOKEN}"\n', encoding="utf-8")
    assert [h["line"] for h in scrub_directory(tmp_path)["secret_hits"]] == [2]


def test_clean_junk_never_follows_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep\n", encoding="utf-8")
    (outside / "old.bak").write_text("keep\n", encoding="utf-8")
    root = tmp_path / "root"
    root.mkdir()
    (root / "__pycache__").symlink_to(outside, target_is_directory=True)
    (root / "x.bak").symlink_to(outside / "keep.txt")
    (root / "link").symlink_to(outside, target_is_directory=True)
    junk = scrub_directory(root)["junk_paths"]
    assert set(junk) == {"__pycache__", "x.bak"}
    clean_junk(root, [*junk, "link/old.bak", "../outside/old.bak", ".."], apply=True)
    assert not (root / "x.bak").is_symlink() and not (root / "__pycache__").is_symlink()
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt", "old.bak"]


# --- map, hooks, cache --------------------------------------------------------------

def test_hook_snippet_refuses_python_and_symlinked_hooks(tmp_path: Path) -> None:
    py = tmp_path / "pre-commit"
    py.write_text("#!/usr/bin/env python3\nprint(1)\n", encoding="utf-8")
    changed, problem = repo_map.add_hook_snippet(py, "# mark", "# mark\necho hi\n")
    assert not changed and "not a shell script" in problem
    assert py.read_text(encoding="utf-8") == "#!/usr/bin/env python3\nprint(1)\n"

    target = tmp_path / "shared.sh"
    target.write_text("#!/bin/sh\necho shared\n", encoding="utf-8")
    link = tmp_path / "post-merge"
    link.symlink_to(target)
    changed, problem = repo_map.add_hook_snippet(link, "# mark", "# mark\necho hi\n")
    assert not changed and "symlink" in problem
    assert target.read_text(encoding="utf-8") == "#!/bin/sh\necho shared\n"


def test_map_name_stays_inside_the_cache(tmp_path: Path, _private_cache: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
    for name in ("../../x", "/etc/x", "..\\x"):
        out = Path(repo_map.build_repo_map(proj, name=name)["map_file"])
        assert out.resolve().parent == (_private_cache / "maps").resolve()
        assert out.stat().st_mode & 0o077 == 0
    assert (_private_cache / "maps").stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError):
        repo_map.build_repo_map(proj, name="..")


def test_cache_dir_follows_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("one", "two"):
        monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(tmp_path / name))
        assert config.get_cache_dir() == tmp_path / name
        assert repo_map.maps_dir() == tmp_path / name / "maps"


def test_missing_explicit_config_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        config.load_config(tmp_path / "nope.json")


def test_python_dash_m_runs_the_cli() -> None:
    res = subprocess.run([sys.executable, "-m", "bag_of_tricks", "--version"], cwd=REPO, capture_output=True, text=True)
    assert res.returncode == 0 and res.stdout.startswith("bag-of-tricks ")


# --- fleet ----------------------------------------------------------------------------

def _row(host: str, load: float, free: int) -> dict:
    return {"host": host, "online": True, "load1": load, "load_ratio": load, "cpus": 4,
            "mem_avail_mb": free, "root_disk_pct": 10.0}


def test_pick_prefers_an_idle_host_and_reports_meets_min() -> None:
    rows = [_row("busy", 0.5, 8000), _row("idle", 0.0, 8000), {"host": "off", "online": False}]
    best = fleet_ops.pick_best_host(rows)
    assert (best["host"], best["meets_min"]) == ("idle", True)
    best = fleet_ops.pick_best_host(rows, min_free_mb=99_999)
    assert (best["host"], best["meets_min"]) == ("idle", False)
    assert fleet_ops.pick_best_host(rows[2:]) is None


def _fleet_cfg() -> dict:
    return {"locations": {"local_host": "here", "ssh_timeout_sec": 1, "ssh_hosts": [
        {"name": "good", "ssh_target": "good"}, {"name": "slow", "ssh_target": "slow"},
        {"name": "bad", "ssh_target": "-oProxyCommand=x"}]}}


def test_probe_fleet_with_stubbed_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if "slow" in cmd:
            raise subprocess.TimeoutExpired(cmd, 1)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"online": True, "load1": 0.0}), stderr="")

    monkeypatch.setattr(fleet_ops.subprocess, "run", fake_run)
    rows = {r["host"]: r for r in fleet_ops.probe_fleet(_fleet_cfg())}
    assert [rows[h]["online"] for h in ("here", "good", "slow", "bad")] == [True, True, False, False]
    assert "bad ssh_target" in rows["bad"]["error"]
    assert not any("-oProxyCommand=x" in c for c in calls)
    ssh = next(c for c in calls if "good" in c)
    assert ssh[ssh.index("good") - 1] == "--"


def test_sync_with_stubbed_rsync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        if cmd[-1].startswith("slow:"):
            raise subprocess.TimeoutExpired(cmd, 120)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(fleet_ops.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(fleet_ops.subprocess, "run", fake_run)
    rows = {r["host"]: r for r in fleet_ops.sync_to_fleet(tmp_path, "/dst", _fleet_cfg())}
    assert [rows[h]["returncode"] for h in ("good", "slow", "bad")] == [0, 124, 2]
    assert len(calls) == 2 and all("--dry-run" in c for c in calls)
    assert calls[0][-3:] == ["--", f"{tmp_path}/", "good:/dst"]
    assert {".env", "id_rsa*"} <= set(calls[0])
    fleet_ops.sync_to_fleet(tmp_path, "/dst", _fleet_cfg(), apply=True, hosts=["good"])
    assert len(calls) == 3 and "--dry-run" not in calls[-1]


# --- tool index -------------------------------------------------------------------------

def _tools_cfg(tmp_path: Path) -> dict:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    return {"tools": {"sources": [{"path": str(scripts), "mode": "scripts"}], "max_age_sec": 1000}}


def test_tool_flags_survive_long_files_and_df_h(tmp_path: Path) -> None:
    cfg = _tools_cfg(tmp_path)
    pad = "# padding\n" * 5000
    (tmp_path / "scripts" / "long.py").write_text(
        f'"""Long."""\n{pad}URL = "https://api.openai.com/v1"\nprint(URL)\n', encoding="utf-8")
    (tmp_path / "scripts" / "disk.py").write_text(
        'import subprocess\nsubprocess.run(["df", "-h"])\n', encoding="utf-8")
    tools = {t["name"]: t["danger"] for t in tool_index.build_tools_index(cfg)["tools"]}
    assert tools["long.py"] == ["paid-api", "runs-on-h"]
    assert tools["disk.py"] == ["runs-on-h"]


def test_tools_index_is_rebuilt_after_max_age(tmp_path: Path) -> None:
    cfg = _tools_cfg(tmp_path)
    assert tool_index.load_tools_index(cfg)["count"] == 0
    (tmp_path / "scripts" / "new.py").write_text("print(1)\n", encoding="utf-8")
    assert tool_index.load_tools_index(cfg)["count"] == 0  # still fresh
    idx = tool_index.tools_index_path()
    doc = json.loads(idx.read_text(encoding="utf-8"))
    doc["updated_at"] -= 1001
    idx.write_text(json.dumps(doc), encoding="utf-8")
    assert tool_index.load_tools_index(cfg)["count"] == 1


# --- guard --------------------------------------------------------------------------------

def test_guard_passes_lock_fd_and_forwards_signals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    killed: list[tuple[int, int]] = []
    before = signal.getsignal(signal.SIGHUP)

    class FakeProc:
        pid = 4242

        def __init__(self, cmd, **kw) -> None:
            seen.update(kw, cmd=cmd)
            seen["fd_path"] = os.readlink(f"/proc/self/fd/{kw['pass_fds'][0]}")

        def wait(self) -> int:
            for sig in (signal.SIGHUP, signal.SIGTERM):
                signal.raise_signal(sig)
            return -signal.SIGTERM

    monkeypatch.setattr(guard.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(guard.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    rc = guard.run_guarded(["job"], lock_name="t", lock_dir=tmp_path, nice_level=None, idle_io=False)
    assert rc == 128 + signal.SIGTERM
    assert seen["cmd"] == ["job"] and seen["start_new_session"] is True
    assert seen["fd_path"] == str(tmp_path / "t.lock")
    assert killed == [(4242, signal.SIGHUP), (4242, signal.SIGTERM)]
    assert signal.getsignal(signal.SIGHUP) is before


def test_read_capped_refuses_a_linked_folder_on_the_way(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "real").mkdir(parents=True)
    (root / "real" / "a.py").write_text("ok\n")
    (tmp_path / "away").mkdir()
    (tmp_path / "away" / "a.py").write_text("no\n")
    os.symlink(tmp_path / "away", root / "link")
    os.symlink(root / "real", root / "alias")
    os.symlink(root, tmp_path / "root-link")
    for path in (root / "real" / "a.py", root / "alias" / "a.py"):
        assert safety.read_capped(path, root=root) == "ok\n"
    assert safety.read_capped(tmp_path / "root-link" / "real" / "a.py", root=tmp_path / "root-link") == "ok\n"
    for name in ("link/a.py", "real/../../away/a.py"):
        with pytest.raises(OSError):
            safety.read_capped(root / name, root=root)


def test_remote_scan_script_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The script sent over ssh is built as text, so run it for real with a stand-in ssh."""
    from bag_of_tricks.fleet_map import scan_ssh_host

    (tmp_path / "bin").mkdir()
    ssh = tmp_path / "bin" / "ssh"
    ssh.write_text(f"#!/bin/sh\nexec '{sys.executable}' -I -\n")
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ssh.parent}:/usr/bin:/bin")
    (tmp_path / "roots" / "plain").mkdir(parents=True)
    (tmp_path / "roots" / "titled").mkdir()
    (tmp_path / "roots" / "titled" / "README.md").write_text("# A title\n")
    host = {"name": 'my "box"', "ssh_target": "box", "project_roots": [str(tmp_path / "roots")]}
    options = {"skip_dirs": set(), "max_manifest_bytes": 1000, "timeout_sec": 1, "remote_sleep_sec": 0}
    rows, ok = scan_ssh_host(host, **options)
    assert ok and {r["name"]: r["desc"] for r in rows} == {"plain": 'Project on my "box"', "titled": "A title"}
    again, ok = scan_ssh_host(host, prev_map={r["path"]: r for r in rows}, **options)
    assert ok and again == rows


# --- rule literals -----------------------------------------------------------------

def _twins(char: str) -> str:
    """Every character that `(?i)` takes for this one."""
    import re

    rx = re.compile(re.escape(char), re.I)
    return "".join(c for c in map(chr, range(0x3000)) if rx.fullmatch(c))


def test_folding_agrees_with_ignorecase() -> None:
    from bag_of_tricks.safety import fold

    for char in "abcdefghijklmnopqrstuvwxyz_-=":
        assert {fold(t) for t in _twins(char)} == {char}


def test_every_rule_has_literals_and_still_fires() -> None:
    from bag_of_tricks.safety import RULE_LITERALS, SECRET_PATTERNS, find_secrets

    assert set(RULE_LITERALS) == {rule for rule, _ in SECRET_PATTERNS}
    run = "Ab1" * 14
    samples = {
        "private-key": "-----BEGIN RSA " + "PRIVATE KEY-----", "anthropic-key": "sk-ant-" + run,
        "openai-key": "sk-proj-" + run, "github-token": "ghs_" + run, "gitlab-token": "glpat-" + run,
        "aws-access-key": "ASIA" + "ABCDEFGH12345678", "aws-secret-key": "=".join(["AWS_SECRET_ACCESS_KEY", run[:40]]),
        "google-api-key": "AIza" + run[:35], "stripe-key": "rk_live_" + run, "slack-token": "xapp-" + run,
        "npm-token": "npm_" + run[:36], "huggingface-token": "hf_" + run, "telegram-bot-token": "123456789:AA" + run,
        "jwt": ".".join(["eyJ" + run, "eyJ" + run, run]), "url-credentials": "db://me:" + "hunter2hunter@host",
        "password-assign": "PassWd = " + repr("hunter2hunter"), "env-secret-assign": "MY_APIKEY=" + run,
    }
    for rule, text in samples.items():
        assert [r for r, _ in find_secrets(text)] == [rule], rule
    for word in ("api_key", "apiSecret", "secret-key", "access_key", "accessToken", "auth-token", "client_secret",
                 "db_password", "privateKey", "_authToken"):
        assert find_secrets(f"{word}: '{run}'"), word
