"""Every test gets its own cache directory, so no run writes into ~/.cache/bag-of-tricks."""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _private_cache(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache = tmp_path_factory.mktemp("bag-cache")
    monkeypatch.setenv("BAG_OF_TRICKS_CACHE_DIR", str(cache))
    return cache
