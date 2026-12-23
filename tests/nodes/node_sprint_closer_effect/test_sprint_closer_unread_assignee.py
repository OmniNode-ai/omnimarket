# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket whose assignee is not read is never set Done."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_sprint_closer_effect.models import EnumCloserAction
from tests.nodes.node_sprint_closer_effect.closer_fakes import (
    PLAN,
    Linear,
    checks,
    description,
    sources,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("assignee", [None, ""])
def test_unread_assignee_is_never_set_done(assignee: str | None) -> None:
    linear = Linear(description(), assignee=assignee)
    outcome = sources(linear, checks()).run_ticket(PLAN, "OMN-1")
    assert outcome.action is EnumCloserAction.COMMENT_EVIDENCE
    assert outcome.state_set is None
    assert "set_done" not in linear.calls
    assert "assignee was not read" in linear.comments[0]


def test_owner_assignee_is_set_done() -> None:
    linear = Linear(description())
    outcome = sources(linear, checks()).run_ticket(PLAN, "OMN-1")
    assert outcome.state_set == "Done"
