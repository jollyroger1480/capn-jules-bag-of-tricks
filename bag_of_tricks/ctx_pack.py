"""One-shot session cold-start context pack (`bag ctx`).

Builds a compact (~400-token) briefing for a git repo or directory:
  - Repo name, current branch, dirty/untracked counts + top 12 changed paths
  - Last 5 git commits (--oneline -n 5)
  - Detected test/build command(s) (pytest, npm test, cargo test, go test, Makefile, etc.)
  - First non-empty heading/paragraph from README.md
  - Trimmed codemap excerpt via `build_repo_map(repo)["text"]`; for a large repo in Rust, C, C++
    or JS/TS, its crates or directories by size with their public items instead
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .languages import EXT_LANG, language_of
from .repo_map import IGNORE_DIRS, build_repo_map, public_items
from .safety import git_cmd, inside, is_secret_name, read_capped, redact, strip_control

logger = logging.getLogger(__name__)

MAX_CHANGED_PATHS = 12
MAX_README_BYTES = 1024 * 1024
MAX_README_LINE = 4000
DEFAULT_MAX_CHARS = 2400
OVERVIEW_FILES = 150  # from this many source files on, a list of files says less than a list of crates
OVERVIEW_UNITS = 12
UNIT_MANIFESTS = {"Cargo.toml", "package.json"}
UNIT_ITEMS = 8
UNIT_READS = 3  # files opened per crate or directory to find its public items
UNIT_READ_BYTES = 400_000
# Not what a newcomer needs first.
SIDE_DIRS = IGNORE_DIRS | {
    "test", "tests", "testing", "testdata", "fixtures", "__tests__", "e2e", "bench", "benches", "benchmark", "benchmarks",
    "benchs", "examples", "vendor", "third_party", "subprojects", "docs", "doc", "snapshots",
}
ENTRY_FILES = ("lib.rs", "index.ts", "index.tsx", "index.js", "mod.rs", "main.rs")
CMAKE_TESTS_RE = re.compile(r"\benable_testing\s*\(|\binclude\s*\(\s*CTest\s*\)|\badd_test\s*\(", re.I)
CMAKE_TEST_OPTION_RE = re.compile(r"\boption\s*\(\s*(\w*TEST(?:S|ING)?)\s+\"[^\"]*\"\s+OFF\s*\)", re.I)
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


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore") if path.is_file() else ""
    except OSError:
        return ""


def _native_commands(repo: Path) -> list[str]:
    """Commands of the C/C++ build systems and of rustc's own `x`, configure step first when it is still to do."""
    if (repo / "x.py").is_file() and (repo / "src" / "bootstrap").is_dir():
        return ["./x test" if (repo / "x").is_file() else "python3 x.py test"]
    if (repo / "meson.build").is_file():
        ready = (repo / "build" / "build.ninja").is_file()
        return [*([] if ready else ["meson setup build"]), "meson test -C build"]
    if (repo / "CMakeLists.txt").is_file():
        text = _read(repo / "CMakeLists.txt")
        if not CMAKE_TESTS_RE.search(text):
            return ["cmake --build build"]
        option = CMAKE_TEST_OPTION_RE.search(text)
        configure = "cmake -B build" + (f" -D{option[1]}=ON" if option else "")
        ready = (repo / "build" / "CMakeCache.txt").is_file()
        return [*([] if ready else [configure]), "cmake --build build", "ctest --test-dir build"]
    if (repo / "configure.ac").is_file():
        makefile = _read(repo / "Makefile.am")
        test = "make regtest" if re.search(r"^regtest\s*:", makefile, re.M) else "make check"
        if (repo / "Makefile").is_file():
            return [test]
        prepare = ["./autogen.sh"] if (repo / "autogen.sh").is_file() and not (repo / "configure").is_file() else []
        return [*prepare, "./configure", test]
    return []


def detect_test_commands(repo: Path) -> list[str]:
    """Infer likely test/build commands from repo config files without executing anything."""
    cmds: list[str] = []

    def _add(cmd: str) -> None:
        if cmd not in cmds:
            cmds.append(cmd)

    native = _native_commands(repo)
    tests_dir = repo / "tests"
    # In a C/C++ or rustc tree, tests/test_*.py need the built module: only an explicit pytest setup counts.
    has_pytest_tests = not native and tests_dir.is_dir() and any(tests_dir.glob("test_*.py"))
    has_pytest_cmd = False
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        try:
            txt = pyproject.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            txt = ""
        if "[tool.pytest" in txt or ("pytest" in txt and not native) or has_pytest_tests:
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

    if (repo / "Cargo.toml").is_file() and not any(" test" in c and "x" in c.split()[0] for c in native):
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

    if not any(c.startswith("make ") for c in cmds) or native[-1:] != ["cmake --build build"]:
        native = [c for c in native if c not in cmds]
        cmds = cmds[:max(0, 4 - len(native))] + native
    return cmds[:4]


def _source_sizes(root: Path) -> dict[str, int]:
    """Bytes per source file, by path from the root; manifests are listed with size 0."""
    names: list[str] = []
    try:
        listed = _run_git(root, ["ls-files", "-z"], text=False)
        if listed.returncode == 0:
            names = [os.fsdecode(n) for n in listed.stdout.split(b"\0") if n]
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git ls-files failed in %s: %s", root, exc)
    if not names:
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
            names += [os.path.relpath(os.path.join(folder, fn), root) for fn in files]
    sizes: dict[str, int] = {}
    for rel in names:
        base = rel.rsplit("/", 1)[-1]
        if base in UNIT_MANIFESTS:
            sizes[rel] = 0
        elif os.path.splitext(base)[1].lower() in EXT_LANG and not base.endswith(".min.js"):
            try:
                sizes[rel] = os.lstat(root / rel).st_size
            except OSError:
                continue
    return sizes


def _overview(root: Path) -> tuple[str, int] | None:
    """(crates or directories by size with public items, file count) of a repo too large for a list of its files.

    None when the repo is small, or mostly Python and shell: the codemap serves those.
    """
    sizes = _source_sizes(root)
    code = {rel: size for rel, size in sizes.items() if rel.rsplit("/", 1)[-1] not in UNIT_MANIFESTS}
    langs: dict[str, int] = {}
    for rel, size in code.items():
        lang = EXT_LANG[os.path.splitext(rel)[1].lower()]
        langs[lang] = langs.get(lang, 0) + size
    scripts = langs.get("python", 0) + langs.get("shell", 0)
    if len(code) < OVERVIEW_FILES or scripts * 2 >= sum(langs.values()):
        return None

    homes = {rel.rpartition("/")[0] for rel, size in sizes.items() if rel.rsplit("/", 1)[-1] in UNIT_MANIFESTS}
    units: dict[str, list[str]] = {}
    main = {rel for rel in code if not SIDE_DIRS & set(rel.split("/")[:-1])} or set(code)
    for rel in main:
        folder = here = rel.rpartition("/")[0]
        while here and here not in homes:
            here = here.rpartition("/")[0]
        units.setdefault(here or folder, []).append(rel)  # the root manifest covers everything: no unit
    total = {unit: sum(code[rel] for rel in rels) for unit, rels in units.items()}
    by_size = sorted(units, key=lambda unit: (-total[unit], unit))

    top = sorted(langs.items(), key=lambda kv: -kv[1])[:4]
    out = [f"# {len(code)} source files: " + ", ".join(f"{lang} {_size(size)}" for lang, size in top)
           + "; largest parts without tests, with public items:"]
    for unit in by_size[:OVERVIEW_UNITS]:
        items = _unit_items(root, units[unit], code)
        shown = ", ".join(items[:UNIT_ITEMS]) + (", ..." if len(items) > UNIT_ITEMS else "")
        count = len(units[unit])
        out.append(_one_line(f"{unit or '.'}  {_size(total[unit])}, {count} file{'s' * (count > 1)}" + (f": {shown}" if shown else "")))
    if len(by_size) > OVERVIEW_UNITS:
        out.append(f"+{len(by_size) - OVERVIEW_UNITS} smaller parts")
    return "\n".join(out), len(code)


def _size(count: int) -> str:
    return f"{count / 1e6:.1f} MB" if count >= 1e6 else f"{max(1, count // 1000)} KB"


def _unit_items(root: Path, rels: list[str], code: dict[str, int]) -> list[str]:
    """Public items of a crate or directory: from its entry file, then headers, then its largest files."""
    def rank(rel: str) -> tuple[int, int]:
        base = rel.rsplit("/", 1)[-1]
        first = 0 if base in ENTRY_FILES else 1 if base.endswith((".h", ".hpp")) else 2
        return first, rel.count("/") if first == 0 else -code[rel]

    items: dict[str, None] = {}
    readable = [rel for rel in rels if 0 < code[rel] <= UNIT_READ_BYTES]
    for rel in sorted(readable, key=lambda rel: (*rank(rel), rel))[:UNIT_READS]:
        try:
            src = read_capped(root / rel, root=root, max_bytes=UNIT_READ_BYTES)
        except OSError:
            continue
        lang = language_of(Path(rel), src)
        if lang:
            items.update(dict.fromkeys(public_items(src, lang)))
        if len(items) > UNIT_ITEMS:
            break
    return list(items)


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
    overview = _overview(root)
    codemap = (
        {"text": overview[0], "map_file": "", "files_total": overview[1]} if overview
        else build_repo_map(root, cache_dir=cache_dir)
    )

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
    map_header = "\nOverview:\n" if overview else "\nCodemap:\n"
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
