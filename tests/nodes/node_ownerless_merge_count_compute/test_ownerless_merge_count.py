# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The count of merged changes without an owner, asked of the node's handler one row of the rule at a time (OMN-28682).

The rule: none when the merge state was not read; else the number of named changes whose merge time is set and not
after now and whose first owner is none. The handler is imported inside the helper, so that each test fails at its own
assertion while nothing answers.
"""

from __future__ import annotations

import importlib
import typing
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 28, 12, 0, 0, tzinfo=UTC)
EARLIER = NOW - timedelta(days=1)
HANDLER_MODULE = (
    "omnimarket.nodes.node_ownerless_merge_count_compute.handlers."
    "handler_ownerless_merge_count_compute"
)


def change(merged_at: datetime | None, first_owner: str | None) -> dict[str, Any]:
    return {"merged_at": merged_at, "first_owner": first_owner}


def ownerless(state_read: bool, *changes: dict[str, Any]) -> object:
    """Ask the node. The request's type is read from the handler, so moving the records does not move this check."""
    try:
        module = importlib.import_module(HANDLER_MODULE)
        handler = module.HandlerOwnerlessMergeCountCompute()
        request_type = typing.get_type_hints(handler.handle)["request"]
        request = request_type.model_validate(
            {"state_read": state_read, "now": NOW, "changes": changes}
        )
        return handler.handle(request).ownerless_merges
    except (ImportError, NotImplementedError) as exc:
        return f"nothing answers: {type(exc).__name__}"


def test_ownerless_merge_count_an_unread_state_gives_none() -> None:
    """Which changes are merged is not known, so the count is none and not zero."""
    assert ownerless(False) is None


def test_ownerless_merge_count_an_unread_state_gives_none_whatever_the_changes() -> (
    None
):
    """An unread state wins over every change, also one that reads as merged and ownerless."""
    assert ownerless(False, change(EARLIER, None), change(EARLIER, None)) is None


def test_ownerless_merge_count_a_read_state_with_no_named_change_gives_zero() -> None:
    """Nothing was named, and the state was read: the count is known to be zero."""
    assert ownerless(True) == 0


def test_ownerless_merge_count_a_merged_change_without_an_owner_counts() -> None:
    """The one kind of change the count is about."""
    assert ownerless(True, change(EARLIER, None)) == 1


def test_ownerless_merge_count_a_change_not_merged_does_not_count() -> None:
    """With no merge time there is no merged change."""
    assert ownerless(True, change(None, None)) == 0


def test_ownerless_merge_count_an_owned_merged_change_does_not_count() -> None:
    """A change with an owner is credited to it, not counted here."""
    assert ownerless(True, change(EARLIER, "2")) == 0


def test_ownerless_merge_count_a_merge_exactly_at_now_counts() -> None:
    """The bound is inclusive: not after now."""
    assert ownerless(True, change(NOW, None)) == 1


def test_ownerless_merge_count_a_merge_after_now_does_not_count() -> None:
    """A report is as of its now."""
    assert ownerless(True, change(NOW + timedelta(seconds=1), None)) == 0


def test_ownerless_merge_count_two_of_three_merged_changes_have_no_owner() -> None:
    """The count is of changes: two of these three."""
    assert (
        ownerless(
            True,
            change(EARLIER, None),
            change(EARLIER, "1.1"),
            change(NOW - timedelta(hours=1), None),
        )
        == 2
    )
