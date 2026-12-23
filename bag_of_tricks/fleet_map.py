"""Incremental mtime-cached fleet location database (fleet-find / bag find).

Scans configured local project roots, model directories, and optional SSH hosts
into a compact JSON index. Unchanged directories are skipped by (dir_mtime, manifest_mtime)
so daily or on-demand refreshes touch near-zero disk I/O and finish in ~0.2s.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .config import config_sig, expand_path, get_cache_dir, load_config
from .safety import inside, safe_ssh_target, write_private
from .fts_store import fts_is_fresh, query_locations_fts, rebuild_fts

MANIFEST_NAMES = ("project.yaml", "pyproject.toml", "package.json", "Cargo.toml", "README.md")
DOMAIN_TOKEN_RE = re.compile(
    r"\b(?:docker|kubernetes|postgres|redis|fastapi|react|nextjs|blender|ffmpeg|video|audio|"
    r"essay|podcast|pytorch|rocm|cuda|llama|whisper|mcp|cli|bot|scraper|backup|sync|cron|systemd)\w*\b",
    re.I,
)


def index_path(cache_dir: Path | None = None) -> Path:
    return (cache_dir or get_cache_dir()) / "locations.json"


def _find_manifest(d: Path) -> Path | None:
    for name in MANIFEST_NAMES:
        cand = d / name
        # A manifest that is a symlink out of the project would index someone else's file.
        if cand.is_file() and (not cand.is_symlink() or inside(cand, d)):
            return cand
    return None


def _extract_manifest_meta(manifest: Path, max_bytes: int) -> tuple[str, list[str]]:
    tags: list[str] = []
    desc = ""
    try:
        with manifest.open("r", encoding="utf-8", errors="ignore") as fh:
            txt = fh.read(max_bytes)
    except OSError:
        return desc, tags

    name_lower = manifest.name.lower()
    if name_lower == "project.yaml":
        m = re.search(r"^name:\s*(.+)$", txt[:2000], re.M)
        if m:
            desc = m.group(1).strip().strip("\"'")
        if "audio_mix:" in txt or "narration:" in txt:
            tags.extend(["narrated", "essay", "audio_mix"])
    elif name_lower == "package.json":
        try:
            pkg = json.loads(txt)
            desc = str(pkg.get("description") or pkg.get("name") or "").strip()
        except ValueError:
            pass
    elif name_lower in ("pyproject.toml", "cargo.toml"):
        m = re.search(r'^description\s*=\s*"([^"]+)"', txt[:3000], re.M)
        if m:
            desc = m.group(1).strip()
    elif name_lower == "readme.md":
        for ln in txt.splitlines()[:12]:
            s = ln.strip().lstrip("#").strip()
            if s:
                desc = s[:120]
                break

    for tok in set(DOMAIN_TOKEN_RE.findall(txt)):
        tags.append(tok.lower())
    return desc, tags


def scan_local_projects(
    base: Path,
    host: str,
    *,
    skip_dirs: set[str],
    max_manifest_bytes: int = 24576,
    prev_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    items: list[dict[str, Any]] = []
    stats = {"scanned": 0, "cached": 0}
    if not base.is_dir():
        return items, stats
    prev_map = prev_map or {}

    try:
        dir_entries = sorted(os.scandir(base), key=lambda e: e.name)
    except OSError:
        return items, stats

    for entry in dir_entries:
        if not entry.is_dir() or entry.name.startswith(".") or entry.name in skip_dirs:
            continue
        d = Path(entry.path)
        try:
            d_mtime = int(entry.stat().st_mtime)
        except OSError:
            continue
        manifest = _find_manifest(d)
        y_mtime = int(manifest.stat().st_mtime) if manifest else 0
        key = f"{host}:{d}"
        cached = prev_map.get(key)
        if cached and cached.get("d_mtime") == d_mtime and cached.get("y_mtime") == y_mtime:
            items.append(cached)
            stats["cached"] += 1
            continue

        stats["scanned"] += 1
        tags = re.split(r"[-_.\s]+", entry.name.lower())
        desc_parts: list[str] = []
        if manifest:
            mdesc, mtags = _extract_manifest_meta(manifest, max_manifest_bytes)
            if mdesc:
                desc_parts.append(mdesc)
            tags.extend(mtags)
            tags.append(manifest.stem.lower())

        media: list[str] = []
        for sub in (d, d / "output", d / "dist"):
            if sub.is_dir():
                try:
                    for sub_e in os.scandir(sub):
                        if sub_e.is_file() and sub_e.name.lower().endswith((".mp4", ".mkv", ".pdf")):
                            media.append(sub_e.name)
                            if len(media) >= 3:
                                break
                except OSError:
                    pass
        if media:
            desc_parts.append("Outputs: " + ", ".join(sorted(media)[:3]))

        items.append({
            "name": entry.name,
            "host": host,
            "kind": "project",
            "path": str(d),
            "d_mtime": d_mtime,
            "y_mtime": y_mtime,
            "tags": sorted({t for t in tags if t})[:40],
            "desc": " | ".join(desc_parts) or f"Project directory on {host}",
        })
    return items, stats


def scan_local_models(root: Path, host: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not root.is_dir():
        return items
    weight_exts = {".gguf", ".safetensors", ".onnx", ".pth", ".bin", ".sft"}
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return items
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        files: list[str] = []
        try:
            for f in os.scandir(entry.path):
                if f.is_file() and Path(f.name).suffix.lower() in weight_exts:
                    files.append(f.name)
                    if len(files) >= 4:
                        break
        except OSError:
            pass
        items.append({
            "name": f"model:{entry.name}",
            "host": host,
            "kind": "model",
            "path": entry.path,
            "tags": ["model", "ai", entry.name.lower()]
                    + [re.sub(r"[^a-z0-9]+", " ", fn.lower()).strip() for fn in files[:3]],
            "desc": ("Weights: " + ", ".join(files)) if files else f"Model directory ({entry.name})",
        })
    return items


def scan_ssh_host(
    host_cfg: dict[str, Any],
    *,
    skip_dirs: set[str],
    max_manifest_bytes: int,
    timeout_sec: int,
    remote_sleep_sec: float,
    prev_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    host_name = str(host_cfg.get("name") or host_cfg.get("ssh_target") or "")
    ssh_target = str(host_cfg.get("ssh_target") or host_name)
    roots = [str(r) for r in (host_cfg.get("project_roots") or [])]
    if not safe_ssh_target(ssh_target) or not roots:
        return [], False

    prev_mtimes = {
        e["path"]: [e.get("d_mtime", 0), e.get("y_mtime", 0)]
        for e in (prev_map or {}).values()
        if e.get("host") == host_name and e.get("kind") == "project"
    }
    remote_py = f"""
import json, os, re, time
from pathlib import Path
prev = {json.dumps(prev_mtimes)}
roots = {json.dumps(roots)}
skip = {json.dumps(sorted(skip_dirs))}
max_b = {int(max_manifest_bytes)}
sleep_s = {float(remote_sleep_sec)}
manifests = {json.dumps(list(MANIFEST_NAMES))}
out = []
for r in roots:
    base = Path(os.path.expanduser(r))
    if not base.is_dir():
        continue
    for entry in sorted(os.scandir(base), key=lambda e: e.name):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name in skip:
            continue
        d = Path(entry.path)
        try:
            d_mtime = int(entry.stat().st_mtime)
        except OSError:
            continue
        man = None
        for mn in manifests:
            c = d / mn
            if c.is_file() and not c.is_symlink():
                man = c
                break
        y_mtime = int(man.stat().st_mtime) if man else 0
        if prev.get(str(d)) == [d_mtime, y_mtime]:
            out.append({{"path": str(d), "unchanged": True}})
            continue
        tags = re.split(r"[-_.\\s]+", entry.name.lower())
        desc_parts = []
        if man:
            try:
                with man.open("r", encoding="utf-8", errors="ignore") as fh:
                    txt = fh.read(max_b)
                m = re.search(r"^name:\\s*(.+)$", txt[:2000], re.M)
                if m:
                    desc_parts.append(m.group(1).strip().strip("\\"'"))
                elif man.name.lower() == "readme.md":
                    for ln in txt.splitlines()[:10]:
                        s = ln.strip().lstrip("#").strip()
                        if s:
                            desc_parts.append(s[:120])
                            break
                if "audio_mix:" in txt or "narration:" in txt:
                    tags.extend(["narrated", "essay"])
            except OSError:
                pass
        out.append({{
            "name": entry.name,
            "host": {json.dumps(host_name)},
            "kind": "project",
            "path": str(d),
            "d_mtime": d_mtime,
            "y_mtime": y_mtime,
            "tags": sorted(set(t for t in tags if t))[:40],
            "desc": " | ".join(desc_parts) or {json.dumps("Project on " + host_name)},
        }})
        if sleep_s > 0:
            time.sleep(sleep_s)
print(json.dumps(out))
"""
    try:
        proc = subprocess.run(
            [
                "ssh", "-o", f"ConnectTimeout={int(timeout_sec)}",
                "-o", "BatchMode=yes", "--", ssh_target,
                "ionice", "-c", "3", "nice", "-n", "19", "python3", "-I", "-",
            ],
            input=remote_py, capture_output=True, text=True, timeout=max(10, timeout_sec + 15),
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = json.loads(proc.stdout)
            prev_by_path = {
                e["path"]: e for e in (prev_map or {}).values()
                if e.get("host") == host_name and e.get("kind") == "project"
            }
            merged: list[dict[str, Any]] = []
            for row in raw:
                if row.get("unchanged") and row["path"] in prev_by_path:
                    merged.append(prev_by_path[row["path"]])
                elif not row.get("unchanged"):
                    merged.append(row)
            return merged, True
    except Exception:
        pass
    return [], False


def build_location_index(
    cfg: dict[str, Any] | None = None,
    *,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    lcfg = cfg["locations"]
    idx_file = index_path(cache_dir)

    prev_map: dict[str, dict[str, Any]] = {}
    if idx_file.is_file():
        try:
            old = json.loads(idx_file.read_text(encoding="utf-8"))
            for e in old.get("entries", []):
                if e.get("kind") == "project":
                    prev_map[f"{e.get('host')}:{e.get('path')}"] = e
        except (OSError, ValueError):
            pass

    skip_dirs = set(lcfg.get("skip_dirs") or [])
    local_host = str(lcfg.get("local_host") or "local")
    max_b = int(lcfg.get("max_manifest_bytes") or 24576)

    entries: list[dict[str, Any]] = list(lcfg.get("static_locations") or [])
    total_scanned = 0
    total_cached = 0

    for raw_root in lcfg.get("project_roots") or []:
        found, st = scan_local_projects(
            expand_path(raw_root), local_host,
            skip_dirs=skip_dirs, max_manifest_bytes=max_b, prev_map=prev_map,
        )
        entries.extend(found)
        total_scanned += st["scanned"]
        total_cached += st["cached"]

    for raw_mroot in lcfg.get("model_roots") or []:
        entries.extend(scan_local_models(expand_path(raw_mroot), local_host))

    scanned_hosts: list[str] = []
    ssh_hosts = list(lcfg.get("ssh_hosts") or [])
    if ssh_hosts:
        timeout_sec = int(lcfg.get("ssh_timeout_sec") or 2)
        remote_sleep_sec = float(lcfg.get("remote_sleep_sec") or 0.004)

        def _scan_one(hcfg: dict[str, Any]) -> tuple[str, list[dict[str, Any]], bool]:
            hname = str(hcfg.get("name") or hcfg.get("ssh_target") or "")
            rows, ok = scan_ssh_host(
                hcfg,
                skip_dirs=skip_dirs,
                max_manifest_bytes=max_b,
                timeout_sec=timeout_sec,
                remote_sleep_sec=remote_sleep_sec,
                prev_map=prev_map,
            )
            return hname, rows, ok

        with ThreadPoolExecutor(max_workers=min(8, len(ssh_hosts))) as pool:
            for hname, rows, ok in pool.map(_scan_one, ssh_hosts):
                if ok:
                    entries.extend(rows)
                    scanned_hosts.append(hname)
                elif prev_map:
                    # Preserve prior entries if remote host is asleep
                    entries.extend(e for e in prev_map.values() if e.get("host") == hname)

    fts_indexed = rebuild_fts(locations=entries, cache_dir=cache_dir)

    doc = {
        "updated_at": int(time.time()),
        "config_sig": config_sig(lcfg),
        "local_host": local_host,
        "ssh_hosts_scanned": scanned_hosts,
        "scanned": total_scanned,
        "cached": total_cached,
        "fts5": fts_indexed,
        "count": len(entries),
        "entries": entries,
    }
    write_private(idx_file, json.dumps(doc, separators=(",", ":")) + "\n")
    return doc


def load_location_index(
    cfg: dict[str, Any] | None = None,
    *,
    rebuild: bool = False,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    idx_file = index_path(cache_dir)
    max_age = int(cfg["locations"].get("max_age_sec") or 86400)
    if not rebuild and idx_file.is_file():
        try:
            doc = json.loads(idx_file.read_text(encoding="utf-8"))
            fresh = (time.time() - float(doc.get("updated_at", 0))) < max_age
            # An index built from another --config must not answer for this one.
            if fresh and doc.get("config_sig") == config_sig(cfg["locations"]):
                return doc
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return build_location_index(cfg, cache_dir=cache_dir)


def search_locations(
    doc: dict[str, Any],
    terms: list[str],
    *,
    kind: str | None = None,
    host: str | None = None,
    limit: int = 12,
    use_fts: bool = False,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    norm_terms = [t.lower().strip() for t in terms if t.strip()]
    if use_fts and norm_terms and fts_is_fresh(doc, cache_dir):
        fts_hits = query_locations_fts(norm_terms, kind=kind, host=host, limit=limit, cache_dir=cache_dir)
        if fts_hits:
            return fts_hits
    ranked: list[tuple[int, dict[str, Any]]] = []
    for e in doc.get("entries", []):
        if kind and e.get("kind") != kind:
            continue
        if host and e.get("host") != host:
            continue
        if not norm_terms:
            ranked.append((1, e))
            continue
        name = str(e.get("name", "")).lower()
        path = str(e.get("path", "")).lower()
        desc = str(e.get("desc", "")).lower()
        tags = " ".join(e.get("tags") or []).lower()
        score = 0
        matched = 0
        for t in norm_terms:
            s = 0
            if t in name:
                s += 10
            if t in tags:
                s += 6
            if t in desc:
                s += 4
            if t in path:
                s += 2
            if s:
                matched += 1
                score += s
        if matched == len(norm_terms):
            score += 12
        if score > 0:
            ranked.append((score, e))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].get("name", "")))
    return [e for _, e in ranked[:limit]]
