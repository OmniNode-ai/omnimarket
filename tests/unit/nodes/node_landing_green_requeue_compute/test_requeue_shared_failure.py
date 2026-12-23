# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dropped head is not re-admitted when its group's first failed test also failed another pull request's group."""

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
FIRST_DROP = "2026-12-15T11:00:00Z"
SECOND_DROP = "2026-12-15T11:30:00Z"
TEST_ID = "tests/unit/test_widget.py::test_widget_totals"
OTHER_TEST_ID = "tests/unit/test_gadget.py::test_gadget_order"
ONE = "example-repo#1"
TWO = "example-repo#2"


def _live(n: int, **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "head": f"{n:040x}",
        "state": "OPEN",
        "rollup": "SUCCESS",
        "mergeable": "MERGEABLE",
        "merge_state": "CLEAN",
        "queue_rejected": True,
        "queue_ejected_at": FIRST_DROP,
        "queue_failed_test": TEST_ID,
    }
    body.update(kw)
    return body


def _run(
    live: dict[str, Any],
    green: dict[str, Any] | None = None,
    transient: dict[str, Any] | None = None,
) -> Any:
    return HandlerLandingGreenRequeue().handle(
        ModelLandingGreenRequeueRequest.model_validate(
            {
                "live": live,
                "now": NOW,
                "green": green or {},
                "transient": transient or {},
            }
        )
    )


def _shared(result: Any) -> list[dict[str, Any]]:
    return [r for r in result.rows if r["outcome"] == "shared_failure"]


def test_a_test_that_failed_two_pull_requests_groups_refuses_both_with_one_row_each() -> (
    None
):
    result = _run({ONE: _live(1), TWO: _live(2)})
    assert result.green_readmit == frozenset()
    assert [r["outcome"] for r in result.rows] == ["shared_failure"] * 2
    row = result.rows[0]
    assert row["kind"] == "green_requeue"
    assert row["subject"] == f"OmniNode-ai/{ONE}"
    assert row["other_subject"] == f"OmniNode-ai/{TWO}"
    assert row["failed_test"] == TEST_ID
    assert TEST_ID in row["detail"]
    assert ONE in row["detail"]
    assert TWO in row["detail"]


def test_an_earlier_drop_of_another_pull_request_is_remembered() -> None:
    first = _run({ONE: _live(1)})
    assert first.green_readmit == frozenset({ONE})
    # ONE is back in the queue on the next tick: its live read carries no drop.
    queued = _live(1, queue_rejected=False, queue_ejected_at="", queue_failed_test="")
    second = _run(
        {ONE: queued, TWO: _live(2, queue_ejected_at=SECOND_DROP)}, first.green
    )
    assert second.green_readmit == frozenset()
    assert [(r["subject"], r["other_subject"]) for r in _shared(second)] == [
        (f"OmniNode-ai/{TWO}", f"OmniNode-ai/{ONE}")
    ]


def test_the_group_of_a_head_that_is_not_green_is_evidence_too() -> None:
    result = _run({ONE: _live(1, rollup="FAILURE"), TWO: _live(2)})
    assert result.green_readmit == frozenset()
    assert [r["subject"] for r in result.rows] == [f"OmniNode-ai/{TWO}"]


def test_the_refusal_is_recorded_once_a_drop_and_spends_no_budget() -> None:
    live = {ONE: _live(1), TWO: _live(2)}
    first = _run(live)
    again = _run(live, first.green)
    assert again.rows == ()
    assert again.green_readmit == frozenset()
    assert first.green[ONE]["n"] == 0


def test_a_grant_is_withdrawn_when_the_same_test_then_fails_another_group() -> None:
    first = _run({ONE: _live(1)})
    second = _run({ONE: _live(1), TWO: _live(2)}, first.green)
    assert second.green_readmit == frozenset()
    assert len(_shared(second)) == 2


@pytest.mark.parametrize(
    ("other", "kw"),
    [
        (TWO, {"queue_failed_test": OTHER_TEST_ID}),
        (TWO, {"queue_failed_test": ""}),
        ("example-other#2", {}),
    ],
    ids=["another_test", "no_failed_test_read", "another_repository"],
)
def test_a_drop_with_no_shared_test_is_readmitted(
    other: str, kw: dict[str, Any]
) -> None:
    result = _run({ONE: _live(1), other: _live(2, **kw)})
    assert result.green_readmit == frozenset({ONE, other})
    assert _shared(result) == []


def test_a_new_head_of_the_other_pull_request_drops_its_old_failure() -> None:
    first = _run({ONE: _live(1)})
    pushed = _live(9, queue_rejected=False, queue_ejected_at="", queue_failed_test="")
    second = _run({ONE: pushed, TWO: _live(2)}, first.green)
    assert second.green_readmit == frozenset({TWO})


def test_a_base_red_drop_is_neither_refused_nor_evidence() -> None:
    lifted = {"checks": ["unit"], "lifted": True}
    result = _run({ONE: _live(1, base_blocked=lifted), TWO: _live(2)})
    assert result.green_readmit == frozenset({ONE, TWO})
    assert _shared(result) == []


def test_a_runner_or_github_response_drop_keeps_its_transient_readmission() -> None:
    transient = {"ejected_at": FIRST_DROP, "checks": ["unit"]}
    result = _run(
        {
            ONE: _live(1, queue_transient=transient),
            TWO: _live(2, queue_transient=transient),
        }
    )
    assert result.transient_readmit == frozenset({ONE, TWO})
    assert result.green_readmit == frozenset({ONE, TWO})
    assert _shared(result) == []
