# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which reason is named when two apply at once (OMN-28672).

Expected answers are written by hand from the order of the reasons: queued,
unread, target missing, other target, closed unmerged. A change that was never
read keeps its own result, and a preview concludes nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.nodes.node_pr_sweep_conclusion_compute.test_conclusion_per_change_rule import (
    one,
    outcome,
    read,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("outcome_kwargs", "read_kwargs", "reason"),
    [
        ({"target": None}, None, "unread"),
        ({"target": None}, {"repo": None}, "unread"),
        ({"target": None}, {"merged_at": None}, "unread"),
        ({"target": None, "node_id": None}, {}, "unread"),
        ({"target": None}, {"state": "OPEN", "merged_at": None}, "queued"),
        ({"target": None}, {"state": "CLOSED", "merged_at": None}, "target_missing"),
        ({}, {"target": "release", "state": "OPEN", "merged_at": None}, "queued"),
        ({}, {"target": "release", "merged_at": None}, "unread"),
        (
            {},
            {"target": "release", "state": "CLOSED", "merged_at": None},
            "other_target",
        ),
    ],
)
def test_the_first_reason_in_the_order_is_named(
    outcome_kwargs: dict[str, Any],
    read_kwargs: dict[str, Any] | None,
    reason: str,
) -> None:
    reads = [] if read_kwargs is None else [read(**read_kwargs)]
    assert one([outcome(**outcome_kwargs)], reads) == (False, reason)


@pytest.mark.parametrize(
    ("action", "reason"),
    [("held", "held"), ("capped", "capped"), ("failed", "failed")],
)
def test_a_change_that_was_never_read_keeps_its_own_result(
    action: str, reason: str
) -> None:
    assert one([outcome(action=action, target=None, node_id=None)], []) == (
        False,
        reason,
    )


@pytest.mark.parametrize(
    "outcome_kwargs",
    [{"action": "held"}, {"action": "disarmed"}, {"target": None}],
)
def test_a_preview_names_preview_beside_any_other_reason(
    outcome_kwargs: dict[str, Any],
) -> None:
    assert one([outcome(**outcome_kwargs)], [], is_preview=True) == (False, "preview")
