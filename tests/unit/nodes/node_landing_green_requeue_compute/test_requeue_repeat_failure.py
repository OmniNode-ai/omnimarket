# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A head the merge queue dropped twice on the same first failed test is not re-admitted and goes to a fix worker.

The times are those of four recorded merge groups of one head, each of which failed on the same test.
"""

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

NOW = "2026-12-24T19:30:00Z"
DROPS = (
    "2026-12-24T17:54:37Z",
    "2026-12-24T18:25:03Z",
    "2026-12-24T18:47:40Z",
    "2026-12-24T19:25:35Z",
)
HEAD = "08432bed6b620759510a7f2119e7bfd45a5682ec"
TEST_ID = (
    "tests/k8s/test_onex_lab_dev_bus_probe_lane_tenant_omn22221.py::"
    "test_member_declares_the_lane_tenant_as_the_patched_runtimes_do[dev-bus-lane-mirror]"
)
OTHER_TEST_ID = "tests/unit/test_gadget.py::test_gadget_order"
ONE = "example-repo#2732"
TWO = "example-repo#2780"


def _live(ejected: str, **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "head": HEAD,
        "state": "OPEN",
        "rollup": "SUCCESS",
        "mergeable": "MERGEABLE",
        "merge_state": "CLEAN",
        "queue_rejected": True,
        "queue_ejected_at": ejected,
        "queue_failed_test": TEST_ID,
    }
    body.update(kw)
    return body


def _run(live: dict[str, Any], green: dict[str, Any] | None = None) -> Any:
    return HandlerLandingGreenRequeue().handle(
        ModelLandingGreenRequeueRequest.model_validate(
            {"live": live, "now": NOW, "green": green or {}}
        )
    )


def _replay(*lives: dict[str, Any]) -> list[Any]:
    results: list[Any] = []
    marks: dict[str, Any] = {}
    for live in lives:
        results.append(_run(live, marks))
        marks = results[-1].green
    return results


def _outcomes(results: list[Any], short: str) -> list[str]:
    return [
        r["outcome"]
        for result in results
        for r in result.rows
        if r["subject"].endswith(short)
    ]


@pytest.mark.parametrize("merge_state", ["CLEAN", "UNSTABLE"])
def test_repeat_failure_of_the_recorded_drops_is_held_from_the_second(
    merge_state: str,
) -> None:
    results = _replay(
        *({ONE: _live(at, merge_state=merge_state)} for at in DROPS),
    )
    for result in results[1:]:
        assert ONE not in result.green_readmit
        worker = result.fix_worker[ONE]
        assert worker.head == HEAD
        assert worker.failed_test == TEST_ID
        assert worker.removals == (DROPS[0], DROPS[1])
        assert TEST_ID in worker.brief
    rows = [
        r for result in results for r in result.rows if r["outcome"] == "repeat_failure"
    ]
    assert len(rows) == 1
    row = rows[0]
    assert row["subject"] == f"OmniNode-ai/{ONE}"
    assert row["failed_test"] == TEST_ID
    for text in (TEST_ID, DROPS[0], DROPS[1]):
        assert text in row["detail"]
    # No budget is spent on the second drop or later, and the head is never gated as spent.
    assert "spent" not in _outcomes(results, ONE)
    assert results[-1].green[ONE]["n"] == results[0].green[ONE]["n"]


def test_repeat_failure_needs_a_second_removal_not_a_second_tick() -> None:
    first, again = _replay({ONE: _live(DROPS[0])}, {ONE: _live(DROPS[0])})
    assert first.green_readmit == again.green_readmit == frozenset({ONE})
    assert again.fix_worker == {}
    assert again.rows == ()


def test_repeat_failure_counts_a_test_that_returns_after_another_one() -> None:
    results = _replay(
        {ONE: _live(DROPS[0])},
        {ONE: _live(DROPS[1], queue_failed_test=OTHER_TEST_ID)},
        {ONE: _live(DROPS[2])},
    )
    assert results[1].green_readmit == frozenset({ONE})
    assert results[2].green_readmit == frozenset()
    assert results[2].fix_worker[ONE].removals == (DROPS[0], DROPS[2])


@pytest.mark.parametrize(
    "second",
    [
        {"queue_failed_test": OTHER_TEST_ID},
        {"queue_failed_test": ""},
        {"head": "9" * 40},
    ],
    ids=["another_test", "no_failed_test_read", "new_head"],
)
def test_repeat_failure_is_not_read_without_the_same_test_at_the_same_head(
    second: dict[str, Any],
) -> None:
    results = _replay({ONE: _live(DROPS[0])}, {ONE: _live(DROPS[1], **second)})
    assert results[1].green_readmit == frozenset({ONE})
    assert results[1].fix_worker == {}


def test_repeat_failure_is_not_read_for_a_follower_that_inherits_the_failure() -> None:
    follower = {"head": "5" * 40, "queue_group_ahead": [ONE]}
    results = _replay(
        {ONE: _live(DROPS[0]), TWO: _live(DROPS[0], **follower)},
        {ONE: _live(DROPS[1]), TWO: _live(DROPS[1], **follower)},
    )
    assert [TWO in r.green_readmit for r in results] == [True, True]
    assert set(results[1].fix_worker) == {ONE}
    assert "repeat_failure" not in _outcomes(results, TWO)
