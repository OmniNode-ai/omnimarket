# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer changes the state, reads the ticket back as Done and only then writes one comment."""

from __future__ import annotations

import contextlib

import pytest

from tests.nodes.node_sprint_closer_effect.closer_fakes import (
    PLAN,
    Linear,
    checks,
    description,
    sources,
)

pytestmark = pytest.mark.unit


def test_state_then_readback_then_one_comment() -> None:
    linear = Linear(description())
    outcome = sources(linear, checks()).run_ticket(PLAN, "OMN-1")
    assert linear.calls == ["read", "set_done", "read", "comment"]
    assert outcome.commented
    assert outcome.state_set == "Done"


@pytest.mark.parametrize("failure", ["refuse_done", "ignore_done", "unread_after_done"])
def test_a_refused_or_unread_change_writes_no_comment_on_that_run_or_the_next(
    failure: str,
) -> None:
    linear = Linear(description(), **{failure: True})  # type: ignore[arg-type]
    closer = sources(linear, checks())
    for _run in range(2):
        with contextlib.suppress(RuntimeError):
            outcome = closer.run_ticket(PLAN, "OMN-1")
            assert not outcome.commented
            assert outcome.state_set is None
    assert linear.comments == []
