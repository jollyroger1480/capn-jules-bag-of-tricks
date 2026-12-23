"""Static pre-commit secret scanner & safe workspace hygiene cleaner (`bag scrub`).

Catches leaked API keys, private keys, .env files, hardcoded credentials, private
blocklist terms (e.g. your personal username, business name, LAN IPs), and repo junk
BEFORE anything hits git push or a public article.

Safety contract:
  - Secrets are NEVER silently auto-deleted — they are reported with file:line and
    cause a non-zero exit code (ready for git pre-commit hooks).
  - --clean-junk only touches reversible build/editor junk (__pycache__, *.bak, *.swp,
    .DS_Store, *.orig, *.pyc) and runs in dry-run mode unless --apply is passed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import CONFIG_DIR

SKIP_WALK_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build"}
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".mp4", ".mkv", ".mov",
    ".wav", ".mp3", ".flac", ".ogg", ".pdf", ".zip", ".tar", ".gz", ".xz",
    ".gguf", ".safetensors", ".onnx", ".pth", ".bin", ".so", ".dll", ".exe",
    ".woff", ".woff2", ".ttf", ".otf", ".cube", ".blend",
}
SECRET_FILENAMES = {
    ".env", ".env.local", ".env.prod", ".env.production", "id_rsa", "id_ed25519",
    "credentials.json", "service_account.json", "client_secret.json",
}
SECRET_FILENAMES_LOWER = {f.lower() for f in SECRET_FILENAMES}
SECRET_FILE_EXTS = {".pem", ".key", ".p12", ".pfx", ".kdbx"}

JUNK_DIR_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
JUNK_FILE_PATTERNS = (".DS_Store", "Thumbs.db")
JUNK_EXTS = {".bak", ".orig", ".swp", ".swo", ".pyc", ".pyo", ".rej"}

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{24,}\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{28,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b")),
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b")),
    ("telegram-bot-token", re.compile(r"\b[0-9]{8,11}:AA[A-Za-z0-9_-]{30,}\b")),
    ("generic-secret-assign", re.compile(
        r"""(?i)\b(?:api_key|api_secret|access_token|auth_token|client_secret|db_password|private_key)\b\s*[:=]\s*["']([A-Za-z0-9/+_.-]{16,})["']"""
    )),
]

# Ignore obvious placeholder values in docs/examples
PLACEHOLDER_HINTS = ("example", "placeholder", "your_", "replace_me", "changeme", "dummy", "xxxx", "000000")


def load_blocklist(extra_path: Path | None = None) -> list[str]:
    """Load optional local-only private terms (usernames, IPs, company names) to forbid in public repos."""
    terms: list[str] = []
    cand = extra_path or (CONFIG_DIR / "scrub_blocklist.txt")
    if cand.is_file():
        try:
            for ln in cand.read_text(encoding="utf-8", errors="ignore").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    terms.append(s)
        except OSError:
            pass
    return terms


def _is_placeholder(match_str: str) -> bool:
    low = match_str.lower()
    return any(h in low for h in PLACEHOLDER_HINTS)


def _scan_text(
    rel: str,
    text: str,
    block_terms: list[str],
    secret_hits: list[dict[str, Any]],
) -> None:
    for lineno, line in enumerate(text.splitlines(), 1):
        for rule_name, rx in SECRET_PATTERNS:
            m = rx.search(line)
            if m and not _is_placeholder(m.group(0)):
                # Redact matched value so the report itself never leaks the secret!
                redacted = m.group(0)[:6] + "..." + m.group(0)[-3:] if len(m.group(0)) > 12 else "***"
                secret_hits.append({
                    "file": rel,
                    "line": lineno,
                    "rule": rule_name,
                    "snippet": redacted,
                })
        if block_terms:
            low_line = line.lower()
            for bt in block_terms:
                if bt in low_line:
                    secret_hits.append({
                        "file": rel,
                        "line": lineno,
                        "rule": "blocklist-term",
                        "snippet": bt[:2] + "***",
                    })


def _staged_files(root: Path) -> tuple[list[str], str | None]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "diff", "--cached", "--name-only", "--diff-filter=ACMR", "--relative", "-z"],
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], str(exc)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="ignore").strip() or "git diff --cached failed"
        return [], err
    rels = [p.decode("utf-8", errors="surrogateescape") for p in proc.stdout.split(b"\x00") if p]
    return sorted(rels), None


def _read_staged_blob(root: Path, rel: str, max_file_bytes: int, large_file_mb: float) -> tuple[bytes | None, int | None]:
    spec = f":0:./{rel}"
    sz: int | None = None
    try:
        sz_proc = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-s", spec],
            capture_output=True,
            timeout=10,
        )
        if sz_proc.returncode == 0:
            sz = int(sz_proc.stdout.decode("ascii", errors="ignore").strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if sz is not None and (sz == 0 or sz > max_file_bytes):
        return None, sz
    try:
        blob_proc = subprocess.run(
            ["git", "-C", str(root), "show", spec],
            capture_output=True,
            timeout=15,
        )
        if blob_proc.returncode == 0:
            raw = blob_proc.stdout
            return raw, len(raw) if sz is None else sz
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None, sz


def scrub_directory(
    root: Path,
    *,
    blocklist: list[str] | None = None,
    max_file_bytes: int = 1024 * 1024,
    large_file_mb: float = 50.0,
    staged: bool = False,
) -> dict[str, Any]:
    root = root.resolve()
    block_terms = [t.lower() for t in (blocklist or []) if t.strip()]
    secret_hits: list[dict[str, Any]] = []
    junk_paths: list[str] = []
    large_files: list[dict[str, Any]] = []
    files_scanned = 0

    if staged:
        rels, err = _staged_files(root)
        if err is not None:
            return {
                "root": str(root),
                "staged": True,
                "files_scanned": 0,
                "secret_hits": [],
                "junk_paths": [],
                "large_files": [],
                "clean": False,
                "error": err,
            }
        for rel in rels:
            rp = Path(rel)
            fn = rp.name
            low_fn = fn.lower()
            ext = rp.suffix.lower()
            if any(part in JUNK_DIR_NAMES for part in rp.parts[:-1]) or fn in JUNK_FILE_PATTERNS or ext in JUNK_EXTS or fn.endswith("~"):
                junk_paths.append(rel)
                continue
            if low_fn in SECRET_FILENAMES_LOWER or ext in SECRET_FILE_EXTS:
                secret_hits.append({"file": rel, "line": 0, "rule": "secret-file", "snippet": fn})
                continue
            raw, sz = _read_staged_blob(root, rel, max_file_bytes, large_file_mb)
            eff_sz = sz if sz is not None else (len(raw) if raw is not None else None)
            if eff_sz is not None and eff_sz > large_file_mb * 1024 * 1024:
                large_files.append({"file": rel, "size_mb": round(eff_sz / (1024 * 1024), 2)})
            if raw is None or ext in BINARY_EXTS or len(raw) == 0 or len(raw) > max_file_bytes:
                continue
            if b"\x00" in raw[:4096]:
                continue
            files_scanned += 1
            _scan_text(rel, raw.decode("utf-8", errors="ignore"), block_terms, secret_hits)
        return {
            "root": str(root),
            "staged": True,
            "files_scanned": files_scanned,
            "secret_hits": secret_hits,
            "junk_paths": sorted(set(junk_paths)),
            "large_files": large_files,
            "clean": len(secret_hits) == 0,
        }

    for dirpath, dirnames, filenames in os.walk(root):
        dp = Path(dirpath)
        # Flag junk directories and prune them from descending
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
            low_fn = fn.lower()
            ext = fp.suffix.lower()

            if fn in JUNK_FILE_PATTERNS or ext in JUNK_EXTS or fn.endswith("~"):
                junk_paths.append(rel)
                continue

            if low_fn in SECRET_FILENAMES_LOWER or ext in SECRET_FILE_EXTS:
                secret_hits.append({"file": rel, "line": 0, "rule": "secret-file", "snippet": fn})
                continue

            try:
                sz = fp.stat().st_size
            except OSError:
                continue

            if sz > large_file_mb * 1024 * 1024:
                large_files.append({"file": rel, "size_mb": round(sz / (1024 * 1024), 2)})

            if ext in BINARY_EXTS or sz == 0 or sz > max_file_bytes:
                continue

            try:
                raw = fp.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue

            files_scanned += 1
            _scan_text(rel, raw.decode("utf-8", errors="ignore"), block_terms, secret_hits)

    return {
        "root": str(root),
        "staged": False,
        "files_scanned": files_scanned,
        "secret_hits": secret_hits,
        "junk_paths": sorted(set(junk_paths)),
        "large_files": large_files,
        "clean": len(secret_hits) == 0,
    }


def clean_junk(root: Path, junk_rel_paths: list[str], *, apply: bool = False) -> dict[str, Any]:
    root = root.resolve()
    removed: list[str] = []
    for rel in junk_rel_paths:
        target = (root / rel).resolve()
        # Strict containment guard: never delete outside root
        if root not in target.parents:
            continue
        if apply:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
            elif target.exists() or target.is_symlink():
                target.unlink(missing_ok=True)
        removed.append(rel)
    return {"applied": apply, "count": len(removed), "paths": removed}
