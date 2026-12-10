# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host given the settings store answers the goal rule from the store alone: a store with no record, or one that cannot be read,
refuses by name and never falls back to the overlay file root or the plugin clone copy."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.goal_scope_overlay import (
    GOAL_RULE_OVERLAY_ID,
    SETTINGS_STORE_SOURCE,
    GoalScopeOverlayError,
    load_goal_ticket_rule,
)
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_goal_scope_admission_compute.tests.test_goal_scope_overlay_settings_store import (
    document,
    stored,
)
from omnimarket.nodes.node_goal_scope_admission_compute.tests.test_goal_scope_overlay_store_first import (
    env,
    put,
    rule_text,
)

pytestmark = pytest.mark.unit


class _UnreadableStore(InMemoryOverlayStore):
    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        raise ConnectionError("snapshot topic unreachable")


def test_store_answers_even_with_a_file_copy_present(tmp_path: Path) -> None:
    files = tmp_path / "files"
    put(files, GOAL_RULE_OVERLAY_ID, rule_text("OMN-1"))
    rule = load_goal_ticket_rule(
        env(tmp_path, store=files), store=stored(document("OMN-30"))
    )
    assert rule is not None
    assert rule.roots == {"OMN-30"}


def test_store_missing_the_record_refuses_by_name_and_ignores_the_file(
    tmp_path: Path,
) -> None:
    files = tmp_path / "files"
    put(files, GOAL_RULE_OVERLAY_ID, rule_text("OMN-1"))
    with pytest.raises(GoalScopeOverlayError) as err:
        load_goal_ticket_rule(env(tmp_path, store=files), store=InMemoryOverlayStore())
    assert SETTINGS_STORE_SOURCE in str(err.value)
    assert GOAL_RULE_OVERLAY_ID in str(err.value)


def test_unreadable_store_refuses_by_name_and_does_not_read_the_file(
    tmp_path: Path,
) -> None:
    files = tmp_path / "files"
    put(files, GOAL_RULE_OVERLAY_ID, rule_text("OMN-1"))
    with pytest.raises(GoalScopeOverlayError) as err:
        load_goal_ticket_rule(env(tmp_path, store=files), store=_UnreadableStore())
    assert SETTINGS_STORE_SOURCE in str(err.value)
    assert GOAL_RULE_OVERLAY_ID in str(err.value)
    assert "ConnectionError" in str(err.value)
