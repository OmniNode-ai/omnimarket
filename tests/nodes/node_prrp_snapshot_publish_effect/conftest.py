# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publisher's CLI tests run no settings node: its store write is replaced by one that holds the document."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_prrp_snapshot_publish_effect.container import (
    container_prrp_snapshot_publish_effect as container,
)


@pytest.fixture(autouse=True)
def stored_documents(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    held: list[dict[str, Any]] = []

    def write_store(document: dict[str, Any]) -> str:
        held.append(document)
        return ""

    monkeypatch.setattr(container, "write_store", write_store)
    return held
