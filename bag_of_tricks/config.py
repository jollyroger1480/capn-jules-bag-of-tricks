"""Shared config loader for Cap'n Jules' Bag of Tricks (stdlib only, zero private defaults)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("BAG_OF_TRICKS_CONFIG_DIR", Path.home() / ".config" / "bag-of-tricks"))
CACHE_DIR = Path(os.environ.get("BAG_OF_TRICKS_CACHE_DIR", Path.home() / ".cache" / "bag-of-tricks"))
CONFIG_PATH = CONFIG_DIR / "config.json"


def get_cache_dir() -> Path:
    return Path(os.environ.get("BAG_OF_TRICKS_CACHE_DIR", Path.home() / ".cache" / "bag-of-tricks"))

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
        "overrides_file": str(CONFIG_DIR / "overrides.json"),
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
    p = config_path or CONFIG_PATH
    if p.is_file():
        try:
            user_cfg = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                return _deep_merge(DEFAULT_CONFIG, user_cfg)
        except (OSError, ValueError):
            pass
    return _deep_merge(DEFAULT_CONFIG, {})


def expand_path(raw: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(raw)))
