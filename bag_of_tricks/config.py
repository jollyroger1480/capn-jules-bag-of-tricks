"""Shared config loader for Cap'n Jules' Bag of Tricks (stdlib only, zero private defaults)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("BAG_OF_TRICKS_CONFIG_DIR", Path.home() / ".config" / "bag-of-tricks"))
CONFIG_PATH = CONFIG_DIR / "config.json"


def get_cache_dir() -> Path:
    """Read on every call, so a cache directory set after import is honoured."""
    return Path(os.environ.get("BAG_OF_TRICKS_CACHE_DIR", Path.home() / ".cache" / "bag-of-tricks"))


CACHE_DIR = get_cache_dir()  # as of import; new code calls get_cache_dir()

DEFAULT_CONFIG: dict[str, Any] = {
    "locations": {
        "local_host": os.uname().nodename if hasattr(os, "uname") else "local",
        "project_roots": [
            "~/projects",
            "~/code",
            "~/work",
        ],
        "model_roots": [],
        "static_locations": [],
        "ssh_hosts": [],
        "skip_dirs": [
            "node_modules", ".git", "__pycache__", "shared-assets",
            "_archive", "_staging", "_tmp", "venv", ".venv",
        ],
        "max_manifest_bytes": 24576,
        "ssh_timeout_sec": 2,
        "remote_sleep_sec": 0.004,
        "max_age_sec": 86400,
    },
    "tools": {
        "sources": [
            {"path": "~/bin", "mode": "bin"},
            {"path": "~/scripts", "mode": "scripts"},
            {"path": "~/.local/bin", "mode": "localbin"},
        ],
        "mcp_servers_dir": "",
        "docs": [],
        "max_age_sec": 86400,
        "overrides_file": str(CONFIG_DIR / "overrides.json"),
    },
    "fleet": {
        "status_hosts": [],  # ssh names shown by `fleet status` and `diff`, never indexed or picked
        "timing_locks": [],
        "timing_units": [],
        "timing_loops": [],
        "timing_tools": [],
    },
    "floor": {
        "root": "",  # folder with one folder per project; `bag floor` is off without it
        "tools_dir": "",  # folder that holds the perf_floor package (optional)
        "branch": "floor",  # branch of the accepted code
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Defaults merged with the user's config.

    A config file named explicitly must exist, and any config file that exists must be
    valid JSON: falling back to defaults without a word indexes the wrong folders.
    """
    p = config_path or CONFIG_PATH
    if not p.is_file():
        if config_path is not None:
            raise FileNotFoundError(f"config file not found: {p}")
        return _deep_merge(DEFAULT_CONFIG, {})
    try:
        user_cfg = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"config file {p} is not readable JSON: {exc}") from exc
    if not isinstance(user_cfg, dict):
        raise ValueError(f"config file {p} must hold a JSON object")
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


def config_sig(section: Any) -> str:
    """Short fingerprint of a config section, stored in each index so one --config never
    answers from an index another config built."""
    return hashlib.sha1(json.dumps(section, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:12]


def expand_path(raw: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(raw)))
