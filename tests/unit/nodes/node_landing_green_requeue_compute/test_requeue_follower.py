# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A follower in a dropped merge group is re-admitted; the first pull request of the chain that fails the test is held."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_landing_green_requeue_compute.handlers.handler_landing_green_requeue import (
    HandlerLandingGreenRequeue,
)
from omnimarket.nodes.node_landing_green_requeue_compute.models.model_landing_green_requeue import (
    ModelLandingGreenRequeueRequest,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-15T12:00:00Z"
DROP = "2026-12-15T11:00:00Z"
TEST_ID = "tests/unit/test_widget.py::test_widget_totals"
OTHER_TEST_ID = "tests/unit/test_gadget.py::test_gadget_order"
ONE = "example-repo#1"
TWO = "example-repo#2"
THREE = "example-repo#3"


def _live(n: int, *ahead: str, **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "head": f"{n:040x}",
        "state": "OPEN",
        "rollup": "SUCCESS",
        "mergeable": "MERGEABLE",
        "merge_state": "CLEAN",
        "queue_rejected": True,
        "queue_ejected_at": DROP,
        "queue_failed_test": TEST_ID,
        "queue_group_ahead": list(ahead),
    }
    body.update(kw)
    return body


def _run(live: dict[str, Any], green: dict[str, Any] | None = None) -> Any:
    return HandlerLandingGreenRequeue().handle(
        ModelLandingGreenRequeueRequest.model_validate(
            {"live": live, "now": NOW, "green": green or {}}
        )
    )


def _refused(result: Any) -> list[str]:
    return [r["subject"] for r in result.rows if r["outcome"] == "shared_failure"]


def test_a_follower_is_readmitted_and_the_head_of_the_chain_is_held() -> None:
    result = _run({ONE: _live(1), TWO: _live(2, ONE)})
    assert result.green_readmit == frozenset({TWO})
    assert _refused(result) == [f"OmniNode-ai/{ONE}"]
    assert "shared_at" not in result.green[TWO]
    assert result.green[TWO]["n"] == 1


def test_every_follower_of_a_longer_chain_is_readmitted() -> None:
    result = _run({ONE: _live(1), TWO: _live(2, ONE), THREE: _live(3, ONE, TWO)})
    assert result.green_readmit == frozenset({TWO, THREE})
    assert _refused(result) == [f"OmniNode-ai/{ONE}"]


def test_the_first_of_the_chain_to_fail_the_test_is_held_not_the_front_of_the_group() -> (
    None
):
    front = _live(1, queue_failed_test=OTHER_TEST_ID)
    result = _run({ONE: front, TWO: _live(2, ONE), THREE: _live(3, ONE, TWO)})
    assert result.green_readmit == frozenset({ONE, THREE})
    assert _refused(result) == [f"OmniNode-ai/{TWO}"]


def test_a_follower_is_readmitted_when_the_failure_ahead_was_read_on_an_earlier_tick() -> (
    None
):
    first = _run({ONE: _live(1)})
    queued = _live(1, queue_rejected=False, queue_ejected_at="", queue_failed_test="")
    second = _run({ONE: queued, TWO: _live(2, ONE)}, first.green)
    assert second.green_readmit == frozenset({TWO})
    assert _refused(second) == []


@pytest.mark.parametrize(
    "ahead", [(), (THREE,)], ids=["nothing_ahead", "ahead_has_no_failure"]
)
def test_no_follower_chain_between_two_pull_requests_refuses_both(
    ahead: tuple[str, ...],
) -> None:
    result = _run({ONE: _live(1), TWO: _live(2, *ahead)})
    assert result.green_readmit == frozenset()
    assert _refused(result) == [f"OmniNode-ai/{ONE}", f"OmniNode-ai/{TWO}"]


def test_a_follower_keeps_its_requeue_budget_limit() -> None:
    spent = {TWO: {"head": f"{2:040x}", "n": 3}}
    result = _run({ONE: _live(1), TWO: _live(2, ONE)}, spent)
    assert TWO not in result.green_readmit
    assert [r["outcome"] for r in result.rows if r["subject"].endswith(TWO)] == [
        "spent"
    ]
