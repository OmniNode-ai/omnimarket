# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Collect live dev tag lineage tests only when ONEX_DEV_TAG_LINEAGE_LIVE=1.

A subdirectory conftest cannot register CLI options or markers, so the gate is
an environment variable; collected-then-skipped tests are refused by the
repo's skip-count ratchet.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# Read at import, before any test moves XDG_CACHE_HOME.
_CALLERS_UV_CACHE_DIR = os.environ.get("UV_CACHE_DIR") or str(
    Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "uv"
)


@pytest.fixture(autouse=True)
def _cases_get_the_callers_uv_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hand every case the uv cache of whoever started the run (OMN-23932).

    The suite gives each test its own XDG_CACHE_HOME, and uv keeps its cache under
    it, so every command line case fetched all of its dependencies over the network
    again. uv reads UV_CACHE_DIR first, so the suite's cache home stays as it is.
    """
    monkeypatch.setenv("UV_CACHE_DIR", _CALLERS_UV_CACHE_DIR)


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool:
    if not collection_path.name.startswith("test_"):
        return False
    return os.environ.get("ONEX_DEV_TAG_LINEAGE_LIVE") != "1"
