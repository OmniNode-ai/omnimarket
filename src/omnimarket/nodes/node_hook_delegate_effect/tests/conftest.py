# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every test in this node writes routing rows to its own store.

The evidence store path is fixed from ``Path.home()`` at import, so setting
HOME in a test does not move it: without this, each prompt a test sends would
add a row to the real ~/.omninode/delegation/delegation.sqlite (OMN-23413 AC53).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.projection import sqlite_database


@pytest.fixture(autouse=True)
def routing_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "evidence" / "delegation.sqlite"
    path.parent.mkdir()
    monkeypatch.setattr(sqlite_database, "_DEFAULT_EVIDENCE_DB_PATH", path)
    return path
