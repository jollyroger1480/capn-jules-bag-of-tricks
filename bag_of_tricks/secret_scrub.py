"""Static pre-commit secret scanner & safe workspace hygiene cleaner (`bag scrub`).

Catches leaked API keys, private keys, .env files, hardcoded credentials, private
blocklist terms (e.g. your personal username, business name, LAN IPs), and repo junk
BEFORE anything hits git push or a public article.

Safety contract:
  - Secrets are NEVER silently auto-deleted — they are reported with file:line and
    cause a non-zero exit code (ready for git pre-commit hooks).
  - A file the scanner could not read is always listed under "unscanned"; with --staged
    or --strict it also fails the scan, because "not read" must not pass as "clean" there.
  - Backup copies (*.bak, *.orig, *~) are junk AND are still scanned for secrets.
  - --clean-junk only touches reversible build/editor junk (__pycache__, *.bak, *.swp,
    .DS_Store, *.orig, *.pyc) and runs in dry-run mode unless --apply is passed.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from bisect import bisect_right
from itertools import accumulate
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR
from .safety import (
    RULE_LITERALS,
    find_secrets,
    fold,
    git_cmd,
    is_secret_name,
    mask,
    rules_for,
    secret_value,
    strip_control,
)

SKIP_WALK_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build"}
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".mp4", ".mkv", ".mov",
    ".wav", ".mp3", ".flac", ".ogg", ".pdf", ".zip", ".tar", ".gz", ".xz",
    ".gguf", ".safetensors", ".onnx", ".pth", ".bin", ".so", ".dll", ".exe",
    ".woff", ".woff2", ".ttf", ".otf", ".cube", ".blend",
}
JUNK_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
JUNK_FILE_PATTERNS = (".DS_Store", "Thumbs.db")
JUNK_EXTS = {".bak", ".orig", ".swp", ".swo", ".pyc", ".pyo", ".rej"}
# Junk whose bytes are compiled or editor-internal: flagged as junk, content not scanned.
JUNK_OPAQUE_EXTS = {".pyc", ".pyo"}
# Files up to this size are scanned whole; bigger ones are reported as unscanned.
MAX_SCAN_BYTES = 20 * 1024 * 1024


def load_blocklist(extra_path: Path | None = None) -> list[str]:
    """Load optional local-only private terms (usernames, IPs, company names) to forbid in public repos.

    A path given explicitly must exist: a typo must not turn the blocklist off without a word.
    """
    terms: list[str] = []
    cand = extra_path or (CONFIG_DIR / "scrub_blocklist.txt")
    if extra_path is not None and not cand.is_file():
        raise FileNotFoundError(f"blocklist file not found: {cand}")
    if cand.is_file():
        try:
            for ln in cand.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    terms.append(s)
        except OSError:
            if extra_path is not None:
                raise
    return terms


def _is_junk_name(fn: str) -> bool:
    return fn in JUNK_FILE_PATTERNS or os.path.splitext(fn)[1].lower() in JUNK_EXTS or fn.endswith("~")


def _scan_text(
    rel: str,
    text: str,
    block_terms: list[str],
    secret_hits: list[dict[str, Any]],
) -> None:
    """Find the lines that hold a rule's literal text, then check each of those lines exactly."""
    lines = text.split("\n")
    folded = fold(text)
    starts = list(accumulate((len(ln) + 1 for ln in folded.split("\n")), initial=0))

    candidates: set[int] = set()
    for literal in {lit for rule, _rx in rules_for(folded) for lit in RULE_LITERALS[rule]}:
        at = folded.find(literal)
        while at != -1:
            lineno = bisect_right(starts, at)
            candidates.add(lineno)
            at = folded.find(literal, starts[lineno])  # one hit per line is enough
    for lineno in sorted(candidates):
        for rule_name, m in find_secrets(lines[lineno - 1]):
            # Mask the value so the report itself never leaks the secret.
            secret_hits.append({"file": rel, "line": lineno, "rule": rule_name, "snippet": mask(secret_value(m))})

    low = text.lower() if block_terms else ""
    for term in block_terms:
        if term in low:
            for lineno, line in enumerate(lines, 1):
                if term in line.lower():
                    secret_hits.append({"file": rel, "line": lineno, "rule": "blocklist-term", "snippet": term[:2] + "***"})


def _decode(raw: bytes) -> str:
    # NUL bytes do not make a file safe: a secret can sit behind one. Drop them and scan.
    return raw.replace(b"\x00", b"").decode("utf-8", errors="ignore")


def _staged_entries(root: Path) -> tuple[list[tuple[str, str]], str | None]:
    """(path, blob sha) for every staged add/change. Submodule links are left out."""
    try:
        proc = subprocess.run(
            git_cmd(root, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames",
                    "--diff-filter=ACM", "--relative", "-z"),
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], str(exc)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip() or "git diff --cached failed"
        return [], err
    toks = proc.stdout.split(b"\x00")
    out: list[tuple[str, str]] = []
    idx = 0
    while idx + 1 < len(toks):
        meta = toks[idx].decode("ascii", errors="ignore").split()
        path = toks[idx + 1].decode("utf-8", errors="surrogateescape")
        idx += 2
        if len(meta) < 5 or not meta[0].startswith(":"):
            continue
        if meta[1] == "160000":
            continue
        out.append((path, meta[3]))
    return sorted(out), None


def _read_blobs(root: Path, shas: list[str]) -> dict[str, bytes | None]:
    """Read many blobs with one `git cat-file --batch`. None = missing or over MAX_SCAN_BYTES."""
    out: dict[str, bytes | None] = {}
    want = sorted(set(shas))
    if not want:
        return out
    with tempfile.TemporaryFile() as req:
        req.write(("\n".join(want) + "\n").encode("ascii"))
        req.seek(0)
        try:
            proc = subprocess.Popen(git_cmd(root, "cat-file", "--batch"), stdin=req,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return out
        assert proc.stdout is not None
        try:
            for sha in want:
                header = proc.stdout.readline().split()
                if len(header) < 3 or not header[2].isdigit():
                    out[sha] = None  # "<sha> missing"
                    continue
                size = int(header[2])
                if size > MAX_SCAN_BYTES:
                    left = size + 1
                    while left > 0:
                        chunk = proc.stdout.read(min(left, 1 << 20))
                        if not chunk:
                            break
                        left -= len(chunk)
                    out[sha] = None
                    continue
                data = proc.stdout.read(size)
                proc.stdout.read(1)
                out[sha] = data if len(data) == size else None
        finally:
            proc.stdout.close()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    return out


def _report(root: Path, staged: bool, **kw: Any) -> dict[str, Any]:
    rep: dict[str, Any] = {
        "root": str(root),
        "staged": staged,
        "files_scanned": 0,
        "secret_hits": [],
        "junk_paths": [],
        "large_files": [],
        "unscanned": [],
        "clean": False,
    }
    rep.update(kw)
    return rep


def scrub_directory(
    root: Path,
    *,
    blocklist: list[str] | None = None,
    max_file_bytes: int = MAX_SCAN_BYTES,
    large_file_mb: float = 50.0,
    staged: bool = False,
    strict: bool = False,
) -> dict[str, Any]:
    """Scan a directory, a single file, or (staged=True) the git index of a repo.

    Unscanned files are always listed; they make `clean` False when `staged` or `strict`.
    """
    root = root.resolve()
    block_terms = [t.lower() for t in (blocklist or []) if t.strip()]
    secret_hits: list[dict[str, Any]] = []
    junk_paths: list[str] = []
    large_files: list[dict[str, Any]] = []
    unscanned: list[dict[str, str]] = []
    files_scanned = 0
    max_file_bytes = min(max_file_bytes, MAX_SCAN_BYTES)

    if not root.exists():
        return _report(root, staged, error=f"path not found: {root}")

    def check(rel: str, fn: str, size: int | None, load: Any) -> None:
        """Shared per-file policy for the staged and on-disk walks."""
        nonlocal files_scanned
        ext = os.path.splitext(fn)[1].lower()
        if _is_junk_name(fn):
            junk_paths.append(rel)
            if ext in JUNK_OPAQUE_EXTS or fn in JUNK_FILE_PATTERNS:
                return
        if is_secret_name(fn):
            secret_hits.append({"file": rel, "line": 0, "rule": "secret-file", "snippet": strip_control(fn)})
            return
        if size is not None and size > large_file_mb * 1024 * 1024:
            large_files.append({"file": rel, "size_mb": round(size / (1024 * 1024), 2)})
        if ext in BINARY_EXTS or size == 0:
            return
        if size is not None and size > max_file_bytes:
            unscanned.append({"file": rel, "reason": f"over {max_file_bytes // (1024 * 1024)} MB"})
            return
        raw = load()
        if raw is None:
            unscanned.append({"file": rel, "reason": "could not be read"})
            return
        if not raw:
            return
        files_scanned += 1
        _scan_text(rel, _decode(raw), block_terms, secret_hits)

    if staged:
        if not root.is_dir():
            return _report(root, True, error=f"--staged needs a directory inside a git repo: {root}")
        entries, err = _staged_entries(root)
        if err is not None:
            return _report(root, True, error=err)
        wanted = [sha for rel, sha in entries if os.path.splitext(rel)[1].lower() not in BINARY_EXTS]
        blobs = _read_blobs(root, wanted)
        for rel, sha in entries:
            rp = Path(rel)
            if any(part in JUNK_DIR_NAMES for part in rp.parts[:-1]):
                junk_paths.append(rel)
                continue
            check(rel, rp.name, None, lambda sha=sha: blobs.get(sha))
    elif root.is_file():
        def load_one() -> bytes | None:
            try:
                return root.read_bytes()
            except OSError:
                return None
        try:
            one_size: int | None = root.stat().st_size
        except OSError:
            one_size = None
        check(root.name, root.name, one_size, load_one)
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            keep_dirs = []
            for dn in sorted(dirnames):
                if dn in JUNK_DIR_NAMES:
                    junk_paths.append(str((dp / dn).relative_to(root)))
                    continue
                if dn in SKIP_WALK_DIRS:
                    continue
                keep_dirs.append(dn)
            dirnames[:] = keep_dirs

            for fn in sorted(filenames):
                fp = dp / fn
                rel = str(fp.relative_to(root))
                try:
                    st = fp.lstat()
                except OSError:
                    unscanned.append({"file": rel, "reason": "could not be read"})
                    continue
                if stat.S_ISLNK(st.st_mode):
                    # The link itself holds no content; its target is scanned where it lives.
                    if _is_junk_name(fn):
                        junk_paths.append(rel)
                    elif is_secret_name(fn):
                        secret_hits.append({"file": rel, "line": 0, "rule": "secret-file", "snippet": strip_control(fn)})
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue

                def load(fp: Path = fp) -> bytes | None:
                    try:
                        return fp.read_bytes()
                    except OSError:
                        return None
                check(rel, fn, st.st_size, load)

    return _report(
        root,
        staged,
        files_scanned=files_scanned,
        secret_hits=sorted(secret_hits, key=lambda h: (h["file"], h["line"])),
        junk_paths=sorted(set(junk_paths)),
        large_files=large_files,
        unscanned=unscanned,
        clean=not secret_hits and not (unscanned and (staged or strict)),
    )


def _prefix_rel(label: str, rel: str, is_file: bool) -> str:
    if is_file:
        return label
    return rel if label == "." else os.path.join(label, rel)


def scrub_paths(
    paths: list[Path] | tuple[Path, ...],
    *,
    blocklist: list[str] | None = None,
    max_file_bytes: int | None = None,
    large_file_mb: float | None = None,
    staged: bool = False,
    strict: bool = False,
    clean: bool = False,
    apply: bool = False,
) -> dict[str, Any]:
    """Scan one or more directories/files and aggregate counts and findings cleanly."""
    seen: set[Path] = set()
    unique: list[Path] = []
    for p in paths or [Path(".")]:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(p)

    kw: dict[str, Any] = {"blocklist": blocklist, "staged": staged, "strict": strict}
    if max_file_bytes is not None:
        kw["max_file_bytes"] = max_file_bytes
    if large_file_mb is not None:
        kw["large_file_mb"] = large_file_mb

    if len(unique) == 1:
        rep = scrub_directory(unique[0], **kw)
        if clean and not staged and not rep.get("error") and rep["junk_paths"]:
            rep["junk_cleanup"] = clean_junk(unique[0], rep["junk_paths"], apply=apply)
        return rep

    roots: list[str] = []
    files_scanned = 0
    secret_hits: list[dict[str, Any]] = []
    junk_paths: list[str] = []
    large_files: list[dict[str, Any]] = []
    unscanned: list[dict[str, str]] = []
    cleaned_paths: list[str] = []

    for p in unique:
        rep = scrub_directory(p, **kw)
        if rep.get("error"):
            return rep
        roots.append(rep["root"])
        files_scanned += rep["files_scanned"]
        is_file = p.is_file() and not staged
        label = str(p)
        secret_hits.extend({**h, "file": _prefix_rel(label, h["file"], is_file)} for h in rep["secret_hits"])
        prefixed_junk = [_prefix_rel(label, j, is_file) for j in rep["junk_paths"]]
        junk_paths.extend(prefixed_junk)
        large_files.extend({**lf, "file": _prefix_rel(label, lf["file"], is_file)} for lf in rep["large_files"])
        unscanned.extend({**u, "file": _prefix_rel(label, u["file"], is_file)} for u in rep["unscanned"])
        if clean and not staged and rep["junk_paths"]:
            c_rep = clean_junk(p, rep["junk_paths"], apply=apply)
            cleaned_paths.extend(_prefix_rel(label, j, is_file) for j in c_rep["paths"])

    out: dict[str, Any] = {
        "root": ", ".join(roots),
        "roots": roots,
        "staged": staged,
        "files_scanned": files_scanned,
        "secret_hits": sorted(secret_hits, key=lambda h: (h["file"], h["line"])),
        "junk_paths": sorted(set(junk_paths)),
        "large_files": large_files,
        "unscanned": unscanned,
        "clean": not secret_hits and not (unscanned and (staged or strict)),
    }
    if clean and not staged and junk_paths:
        out["junk_cleanup"] = {"applied": apply, "count": len(cleaned_paths), "paths": cleaned_paths}
    return out


def clean_junk(root: Path, junk_rel_paths: list[str], *, apply: bool = False) -> dict[str, Any]:
    """Delete junk paths. A symlink is removed as a link; what it points at is never touched."""
    root = root.resolve()
    removed: list[str] = []
    for rel in junk_rel_paths:
        raw = root / rel
        try:
            parent = raw.parent.resolve()
        except (OSError, RuntimeError):
            continue
        target = parent / raw.name
        # Strict containment guard: never delete outside root, never follow the leaf.
        if parent != root and root not in parent.parents:
            continue
        if raw.name in ("", ".", ".."):
            continue
        if apply:
            if target.is_symlink():
                target.unlink(missing_ok=True)
            elif target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists():
                target.unlink(missing_ok=True)
        removed.append(rel)
    return {"applied": apply, "count": len(removed), "paths": removed}
