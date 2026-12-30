# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-state projection reads the goal's ticket roots from the settings store (OMN-27741).

A settings set no longer rewrites ``goal_scope_ticket_rule/overlay.yaml``, so a reader that took the file would keep stale roots.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import (
    InMemoryOverlayStore,
)
from omnimarket.nodes.node_work_state_projection_effect import runtime_work_state

pytestmark = pytest.mark.unit

RULE = "goal_scope_ticket_rule"


def _store(roots: list[str]) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    asyncio.run(
        store.write_version(
            {
                "overlay_id": RULE,
                "digest": "d",
                "revision": 2,
                "loaded_at": "2026-12-17T00:00:00+00:00",
                "document": {"ticket_roots": roots, "max_depth": 3},
            }
        )
    )
    return store


def test_goal_scope_ticket_roots_read_from_store(tmp_path: Path) -> None:
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "empty")}
    got = runtime_work_state._read_yaml_overlay(
        RULE, "NO_SUCH_FILE_ENV", env, declared_only=True, store=_store(["OMN-9"])
    )
    assert got is not None
    assert got["ticket_roots"] == ["OMN-9"]
    # control: without the store and with no file the overlay is absent
    assert (
        runtime_work_state._read_yaml_overlay(
            RULE, "NO_SUCH_FILE_ENV", env, declared_only=True
        )
        is None
    )


def test_the_store_document_wins_over_a_stale_file(tmp_path: Path) -> None:
    root = tmp_path / "roots" / RULE
    root.mkdir(parents=True)
    (root / "overlay.yaml").write_text("ticket_roots: [OMN-1]\n", encoding="utf-8")
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots")}
    got = runtime_work_state._read_yaml_overlay(
        RULE, "NO_SUCH_FILE_ENV", env, declared_only=True, store=_store(["OMN-9"])
    )
    assert got is not None
    assert got["ticket_roots"] == ["OMN-9"]
