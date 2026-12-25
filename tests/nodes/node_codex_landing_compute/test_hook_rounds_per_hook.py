# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hook-preflight retry rounds are counted for each failing hook (OMN-24650 AC7)."""

import pytest

from omnimarket.nodes.node_codex_landing_compute import NodeCodexLandingCompute
from omnimarket.nodes.node_codex_landing_compute.models.model_codex_landing import (
    ModelCodexLandingRequest,
)

pytestmark = pytest.mark.unit

_LIMIT = 3


def _run(*rounds: tuple[str, ...]) -> list[str | None]:
    """Drive the node as a caller does, carrying the counts from round to round."""
    spent: dict[str, int] = {}
    answers: list[str | None] = []
    for number, failing in enumerate(rounds, start=1):
        decision = (
            NodeCodexLandingCompute()
            .handle(
                ModelCodexLandingRequest.model_validate(
                    {
                        "worktree": "/worktree",
                        "hook_rounds": {
                            "failing": failing,
                            "spent": spent,
                            "rounds_used": number,
                            "hook_limit": _LIMIT,
                        },
                    }
                )
            )
            .rounds_decision
        )
        assert decision is not None
        spent = decision.spent
        answers.append(decision.exhausted_hook)
    return answers


def test_rounds_per_hook_late_hook_still_gets_its_attempts():
    answers = _run(("a",), ("a",), ("b",), ("b",))
    assert answers == [None, None, None, None]


def test_rounds_per_hook_exhausts_on_its_own_third_failing_round():
    assert _run(("a",), ("a",), ("a",)) == [None, None, "a"]


def test_rounds_per_hook_names_the_spent_hook_not_the_first_failing_one():
    assert _run(("a",), ("a",), ("b", "a")) == [None, None, "a"]


def test_rounds_per_hook_run_total_is_twice_the_hook_limit():
    answers = _run(("a",), ("b",), ("c",), ("d",), ("e",), ("f",))
    assert answers == [None, None, None, None, None, "f"]


@pytest.mark.parametrize(
    ("spent", "rounds_used", "exhausted"),
    [({"b": 1}, 3, None), ({"b": 3}, 3, "b"), ({"b": 1}, 6, "b")],
)
def test_rounds_per_hook_check_before_a_round_spends_nothing(
    spent, rounds_used, exhausted
):
    result = NodeCodexLandingCompute().handle(
        ModelCodexLandingRequest(
            "/worktree",
            hook_rounds={
                "failing": ("b",),
                "spent": spent,
                "rounds_used": rounds_used,
                "hook_limit": _LIMIT,
                "round_ran": False,
            },
        )
    )
    assert result.rounds_decision is not None
    assert result.rounds_decision.spent == spent
    assert result.rounds_decision.exhausted_hook == exhausted
