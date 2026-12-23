"""One-shot session cold-start context pack (`bag ctx`).

Builds a compact (~400-token) briefing for a git repo or directory:
  - Repo name, current branch, dirty/untracked counts + top 12 changed paths
  - Last 5 git commits (--oneline -n 5)
  - Detected test/build command(s) (pytest, npm test, cargo test, go test, Makefile, etc.)
  - First non-empty heading/paragraph from README.md
  - Trimmed codemap excerpt via `build_repo_map(repo)["text"]`
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

from .repo_map import build_repo_map
from .safety import git_cmd, inside, is_secret_name, redact, strip_control

logger = logging.getLogger(__name__)

MAX_CHANGED_PATHS = 12
MAX_README_BYTES = 1024 * 1024
MAX_README_LINE = 4000
DEFAULT_MAX_CHARS = 2400
MAKE_TARGET_RE = re.compile(r"^(test|check|build|lint)\s*:(?![:+?]?=)", re.M)
IMAGE_LINE_RE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$")
BADGE_LINE_RE = re.compile(r"^\s*\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)\s*$")
# `<` is excluded inside the tag so a run of "<<<<" stays linear.
HTML_TAG_RE = re.compile(r"<[^<>]+>")


def _run_git(repo: Path, args: list[str], *, text: bool = True, timeout: int = 8) -> subprocess.CompletedProcess:
    decode: dict[str, Any] = {"encoding": "utf-8", "errors": "replace"} if text else {}
    return subprocess.run(git_cmd(repo, *args), capture_output=True, timeout=timeout, **decode)


def _one_line(text: str) -> str:
    return strip_control(text).replace("\n", " ")


def _git_info(repo: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "is_git": False,
        "branch": None,
        "dirty_count": 0,
        "untracked_count": 0,
        "changed_paths": [],
        "recent_commits": [],
        "git_note": None,
    }
    try:
        top = _run_git(repo, ["rev-parse", "--is-inside-work-tree"])
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git rev-parse --is-inside-work-tree failed in %s: %s", repo, exc)
        info["git_note"] = "git timed out" if isinstance(exc, subprocess.TimeoutExpired) else "git unavailable"
        return info
    if top.returncode != 0 or top.stdout.strip() != "true":
        return info
    info["is_git"] = True

    try:
        br = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
        if br.returncode == 0:
            name = br.stdout.strip()
            if name == "HEAD":
                sha = _run_git(repo, ["rev-parse", "--short", "HEAD"])
                info["branch"] = f"detached@{sha.stdout.strip()}" if sha.returncode == 0 else "detached"
            else:
                info["branch"] = _one_line(name)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git branch lookup failed in %s: %s", repo, exc)

    try:
        st = _run_git(repo, ["status", "--porcelain=v1", "-z"], text=False)
        if st.returncode != 0:
            info.update(git_note="status failed", dirty_count=None, untracked_count=None)
        elif st.stdout:
            tokens = st.stdout.split(b"\x00")
            idx = 0
            dirty = 0
            untracked = 0
            changed: list[str] = []
            while idx < len(tokens):
                entry = tokens[idx]
                idx += 1
                if len(entry) < 4:
                    continue
                code = entry[:2].decode("ascii", errors="ignore")
                rel = entry[3:].decode("utf-8", errors="replace")
                if code == "!!":
                    continue
                if code == "??":
                    untracked += 1
                else:
                    dirty += 1
                if ("R" in code or "C" in code) and idx < len(tokens):
                    orig = tokens[idx].decode("utf-8", errors="replace")
                    idx += 1
                    label = f"{code.strip() or 'M'} {orig} -> {rel}"
                else:
                    label = f"{code.strip() or 'M'} {rel}"
                if len(changed) < MAX_CHANGED_PATHS:
                    changed.append(_one_line(label))
            info["dirty_count"] = dirty
            info["untracked_count"] = untracked
            info["changed_paths"] = changed
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git status failed in %s: %s", repo, exc)
        # Unknown is not clean: never report dirty=0 for a status that did not finish.
        timed_out = isinstance(exc, subprocess.TimeoutExpired)
        info.update(git_note="status timed out" if timed_out else "status failed",
                    dirty_count=None, untracked_count=None)

    try:
        lg = _run_git(repo, ["log", "--oneline", "-n", "5"])
        if lg.returncode == 0:
            info["recent_commits"] = [redact(strip_control(ln).strip()) for ln in lg.stdout.split("\n") if ln.strip()][:5]
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git log failed in %s: %s", repo, exc)
    return info


def detect_test_commands(repo: Path) -> list[str]:
    """Infer likely test/build commands from repo config files without executing anything."""
    cmds: list[str] = []

    def _add(cmd: str) -> None:
        if cmd not in cmds:
            cmds.append(cmd)

    tests_dir = repo / "tests"
    has_pytest_tests = tests_dir.is_dir() and any(tests_dir.glob("test_*.py"))
    has_pytest_cmd = False
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        try:
            txt = pyproject.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            txt = ""
        if "[tool.pytest" in txt or "pytest" in txt or has_pytest_tests:
            _add("python3 -m pytest -q")
            has_pytest_cmd = True
    if not has_pytest_cmd:
        setup_cfg = repo / "setup.cfg"
        has_setup_pytest = False
        if setup_cfg.is_file():
            try:
                sc_txt = setup_cfg.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                sc_txt = ""
            has_setup_pytest = "[tool:pytest]" in sc_txt or "[pytest]" in sc_txt
        if (repo / "pytest.ini").is_file() or has_setup_pytest or has_pytest_tests:
            _add("pytest")

    pkg = repo / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8", errors="ignore"))
            scripts = data.get("scripts") if isinstance(data, dict) else None
            if isinstance(scripts, dict):
                test_s = str(scripts.get("test") or "").strip()
                if test_s and "no test specified" not in test_s.lower():
                    _add("npm test")
                if scripts.get("build"):
                    _add("npm run build")
        except (OSError, ValueError):
            pass

    if (repo / "Cargo.toml").is_file():
        _add("cargo test")
    if (repo / "go.mod").is_file():
        _add("go test ./...")

    for mk in ("Makefile", "makefile", "GNUmakefile"):
        mk_path = repo / mk
        if mk_path.is_file():
            txt = mk_path.read_text(encoding="utf-8", errors="ignore")
            targets = sorted(set(MAKE_TARGET_RE.findall(txt)))
            for preferred in ("test", "check", "build"):
                if preferred in targets:
                    _add(f"make {preferred}")
                    break
            break

    if (repo / "CMakeLists.txt").is_file() and not any("make build" in c for c in cmds):
        _add("cmake --build build")

    return cmds[:4]


def _extract_readme_excerpt(repo: Path, max_chars: int = 280) -> str:
    for fn in ("README.md", "readme.md", "README.rst", "README.txt", "README"):
        rp = repo / fn
        if not rp.is_file():
            continue
        if rp.is_symlink() and (not inside(rp, repo) or is_secret_name(rp.resolve().name)):
            continue
        heading = ""
        para_lines: list[str] = []
        in_code = False
        try:
            with rp.open("rb") as fh:
                consumed = 0
                while consumed < MAX_README_BYTES:
                    raw_b = fh.readline(MAX_README_BYTES - consumed)
                    if not raw_b:
                        break
                    consumed += len(raw_b)
                    s = strip_control(raw_b.decode("utf-8", errors="ignore")).strip()[:MAX_README_LINE]
                    if s.startswith("```"):
                        in_code = not in_code
                        continue
                    if in_code:
                        continue
                    if not s:
                        if para_lines:
                            break
                        continue
                    if IMAGE_LINE_RE.match(s) or BADGE_LINE_RE.match(s):
                        continue
                    cleaned = HTML_TAG_RE.sub("", s).strip()
                    if not cleaned:
                        continue
                    if cleaned.startswith("#"):
                        if not heading and not para_lines:
                            heading = cleaned.lstrip("#").strip()
                        elif para_lines:
                            break
                        continue
                    para_lines.append(cleaned)
        except OSError:
            continue
        parts: list[str] = []
        if heading:
            parts.append(heading)
        if para_lines:
            para = " ".join(para_lines)
            if para != heading:
                parts.append(para)
        text = " — ".join(parts) if len(parts) == 2 else (parts[0] if parts else "")
        text = redact(text)
        if len(text) > max_chars:
            text = text[: max_chars - 3].rstrip() + "..."
        return text
    return ""


def _trim_to_chars(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 24:
        return text[:limit]
    marker = "\n... [truncated]"
    budget = limit - len(marker)
    cut = text[:budget]
    nl = cut.rfind("\n")
    if nl > budget // 2:
        cut = cut[:nl]
    return cut.rstrip() + marker


def build_context_pack(
    repo_dir: Path,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    root = repo_dir.resolve()
    git = _git_info(root)
    test_cmds = detect_test_commands(root)
    readme_excerpt = _extract_readme_excerpt(root)
    codemap = build_repo_map(root, cache_dir=cache_dir)

    lines: list[str] = []
    title = f"# CTX: {_one_line(root.name)} ({_one_line(str(root))})"
    if git["is_git"]:
        branch = git["branch"] or "unknown"
        status_note = git["git_note"] or f"dirty={git['dirty_count']}, untracked={git['untracked_count']}"
        lines.append(f"{title} | branch: {branch} | {status_note}")
    else:
        lines.append(f"{title} | {git['git_note'] or 'non-git directory'}")

    if readme_excerpt:
        lines.append(f"README: {readme_excerpt}")
    if test_cmds:
        lines.append("Test/build: " + " ; ".join(test_cmds))
    if git["changed_paths"]:
        lines.append("Changed (top 12):")
        for item in git["changed_paths"]:
            lines.append(f"  {item}")
    if git["recent_commits"]:
        lines.append("Recent commits:")
        for c in git["recent_commits"]:
            lines.append(f"  {c}")

    header_block = "\n".join(lines).rstrip() + "\n"
    map_header = "\nCodemap:\n"
    remaining = max_chars - len(header_block) - len(map_header) - 1

    map_text = (codemap.get("text") or "").rstrip()
    # Drop verbose comment header line when embedding into compact context pack
    map_lines = [ln for ln in map_text.splitlines() if not ln.startswith("# CODEMAP:")]
    compact_map = "\n".join(map_lines).strip()

    if remaining > 40 and compact_map:
        excerpt = _trim_to_chars(compact_map, remaining)
        full_text = header_block + map_header + excerpt + "\n"
    else:
        trimmed = _trim_to_chars(header_block.rstrip(), max_chars)
        full_text = trimmed + ("\n" if max_chars > 0 and len(trimmed) < max_chars else "")

    if len(full_text) > max_chars:
        trimmed = _trim_to_chars(full_text.rstrip(), max_chars)
        full_text = trimmed + ("\n" if max_chars > 0 and len(trimmed) < max_chars else "")

    return {
        "name": root.name,
        "root": str(root),
        "is_git": git["is_git"],
        "branch": git["branch"],
        "dirty_count": git["dirty_count"],
        "untracked_count": git["untracked_count"],
        "changed_paths": git["changed_paths"],
        "recent_commits": git["recent_commits"],
        "git_note": git["git_note"],
        "test_commands": test_cmds,
        "readme_excerpt": readme_excerpt,
        "map_file": codemap["map_file"],
        "map_files_total": codemap["files_total"],
        "chars": len(full_text),
        "approx_tokens": max(1, (len(full_text) + 3) // 4) if full_text else 0,
        "text": full_text,
    }
