# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every test of the MCP server node reads an in-memory settings store, never a host's (OMN-26846)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_mcp_server_effect.handlers import overlay_source_store


@pytest.fixture(autouse=True)
def settings_store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The store the node builds; a test swaps ``["store"]`` for its own."""
    held: dict[str, Any] = {"store": InMemoryOverlayStore()}
    monkeypatch.setattr(
        overlay_source_store, "build_overlay_store", lambda *_a, **_k: held["store"]
    )
    return held
