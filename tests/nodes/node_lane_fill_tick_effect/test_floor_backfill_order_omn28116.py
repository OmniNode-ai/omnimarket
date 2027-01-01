# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28116: within each status group, tickets without a merged change take turns with those with one."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_floor_backfill import (
    HandlerFloorBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorBackfillRequest,
    ModelFloorPlanRequest,
    ModelFloorSnapshot,
    ModelSiteCommit,
    ModelSiteRepo,
)
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)

pytestmark = pytest.mark.unit

SITE = "fix-site: omnimarket@dev:src/omnimarket/handlers/thing.py"
CRITERION = "- [ ] AC1: the change does its thing -- falsifier: pytest"


def _issue(
    number: int, *, updated: str, status_type: str = "unstarted"
) -> dict[str, Any]:
    return {
        "id": f"OMN-{number}",
        "title": f"change {number}",
        "status": "Todo",
        "statusType": status_type,
        "assignee": "",
        "description": f"{SITE}\n\n{CRITERION}",
        "project": "p",
        "children": [],
        "updatedAt": updated,
    }


def _repos(merged: tuple[str, ...]) -> tuple[ModelSiteRepo, ...]:
    return (
        ModelSiteRepo(
            repo="omnimarket",
            base="dev",
            tree=frozenset({"src/omnimarket/handlers/thing.py"}),
            commits=tuple(
                ModelSiteCommit(
                    subject=f"fix: {ticket} a change",
                    paths=("src/omnimarket/handlers/thing.py",),
                )
                for ticket in merged
            ),
        ),
    )


def _plan(
    issues: list[dict[str, Any]],
    merged: tuple[str, ...] = (),
    *,
    out_of_time: Any = None,
) -> Any:
    request = ModelFloorPlanRequest(
        reading=ModelFloorBackfillRequest(count=0, floor=30, pending=0),
        alarm_after_passes=2,
        snapshot=ModelFloorSnapshot(
            operator="operator-id", read_at="2026-12-22T02:00:00Z", issues=tuple(issues)
        ),
        repos=_repos(merged),
        out_of_time=out_of_time,
    )
    return HandlerFloorBackfill().handle(request)


def _ids(plan: Any) -> list[str]:
    assert plan.facts is not None
    return [fact.id for fact in plan.facts.sprint_tickets]


def test_unmerged_first_then_newest_merged() -> None:
    issues = [
        _issue(1, updated="2026-12-21T01:00:00.000Z"),
        _issue(2, updated="2026-12-21T03:00:00.000Z"),
        _issue(3, updated="2026-12-21T02:00:00.000Z"),
    ]
    assert _ids(_plan(issues, ("OMN-2", "OMN-3"))) == ["OMN-1", "OMN-2", "OMN-3"]


def test_interleaving_ends_with_remaining_unmerged() -> None:
    issues = [_issue(n, updated=f"2026-12-21T0{n}:00:00.000Z") for n in range(1, 7)]
    # Newest first: 6,5,4,3,2,1. Merged: 6,4. Unmerged: 5,3,2,1.
    assert _ids(_plan(issues, ("OMN-6", "OMN-4"))) == [
        "OMN-5",
        "OMN-6",
        "OMN-3",
        "OMN-4",
        "OMN-2",
        "OMN-1",
    ]


def test_started_merged_before_unstarted_unmerged() -> None:
    issues = [
        _issue(1, updated="2026-12-21T01:00:00.000Z"),
        _issue(2, updated="2026-12-21T09:00:00.000Z", status_type="started"),
    ]
    assert _ids(_plan(issues, ("OMN-2",))) == ["OMN-2", "OMN-1"]


def test_all_merged_and_all_unmerged_keep_newest_first() -> None:
    issues = [
        _issue(1, updated="2026-12-21T01:00:00.000Z"),
        _issue(2, updated="2026-12-21T03:00:00.000Z"),
        _issue(3, updated="2026-12-21T02:00:00.000Z"),
    ]
    assert _ids(_plan(issues, ("OMN-1", "OMN-2", "OMN-3"))) == [
        "OMN-2",
        "OMN-3",
        "OMN-1",
    ]
    assert _ids(_plan(issues)) == ["OMN-2", "OMN-3", "OMN-1"]


def test_same_ids_each_once_and_same_skipped_without_commits() -> None:
    issues = [
        _issue(1, updated="2026-12-21T01:00:00.000Z"),
        _issue(2, updated="2026-12-21T03:00:00.000Z"),
        _issue(3, updated="2026-12-21T02:00:00.000Z"),
        _issue(4, updated="2026-12-21T04:00:00.000Z", status_type="started"),
        {**_issue(5, updated="2026-12-21T05:00:00.000Z"), "description": CRITERION},
    ]
    with_commits = _plan(issues, ("OMN-2", "OMN-4"))
    without = _plan(issues)
    assert (
        sorted(_ids(with_commits))
        == sorted(_ids(without))
        == ["OMN-1", "OMN-2", "OMN-3", "OMN-4"]
    )
    assert len(_ids(with_commits)) == len(set(_ids(with_commits)))
    assert with_commits.skipped == without.skipped == {"needs-site": 1}


@pytest.mark.parametrize(
    ("asked_before_the_end", "read", "unread"),
    [(0, 0, 3), (1, 0, 3), (2, 0, 3), (3, 0, 3), (4, 1, 2), (5, 2, 1), (6, 3, 0)],
)
def test_time_that_ends_before_the_order_is_whole_reads_no_ticket(
    asked_before_the_end: int, read: int, unread: int
) -> None:
    """Three questions order three tickets; after them the best ticket is read first."""
    asked = iter(range(100))
    issues = [
        _issue(1, updated="2026-12-01T00:00:00.000Z"),
        _issue(2, updated="2026-12-03T00:00:00.000Z"),
        _issue(3, updated="2026-12-02T00:00:00.000Z"),
    ]

    def out_of_time() -> bool:
        return next(asked) >= asked_before_the_end

    plan = _plan(issues, ("OMN-2", "OMN-3"), out_of_time=out_of_time)
    assert _ids(plan) == ["OMN-1", "OMN-2", "OMN-3"][:read]
    assert plan.tickets_unread == unread


def test_time_that_ends_after_the_started_tickets_leaves_every_ticket_unread() -> None:
    asked = iter(range(100))
    issues = [
        _issue(1, updated="2026-12-01T00:00:00.000Z", status_type="started"),
        _issue(2, updated="2026-12-03T00:00:00.000Z"),
    ]
    plan = _plan(issues, (), out_of_time=lambda: next(asked) >= 1)
    assert _ids(plan) == []
    assert plan.tickets_unread == 2


def test_fact_merged_change_matches_commits() -> None:
    issues = [
        _issue(1, updated="2026-12-21T01:00:00.000Z"),
        _issue(2, updated="2026-12-21T02:00:00.000Z"),
    ]
    plan = _plan(issues, ("OMN-2",))
    assert plan.facts is not None
    assert {fact.id: fact.merged_change for fact in plan.facts.sprint_tickets} == {
        "OMN-1": False,
        "OMN-2": True,
    }


@pytest.mark.parametrize("marker", ["falsifier:", "Falsifier:", "FALSIFIER:"])
def test_a_marker_in_any_case_is_judged_by_its_command(marker: str) -> None:
    command = "uv run pytest tests/unit/test_Ready.py"
    issue = _issue(1, updated="2026-12-22T01:00:00Z")
    issue["description"] = (
        f"{SITE}\n\n- [ ] AC1: isolated: it is live -- {marker} observe the system"
        f"\n- [ ] AC2: isolated: it is ready -- {marker} {command}"
    )

    plan = _plan([issue])

    assert plan.facts is not None
    (fact,) = plan.facts.sprint_tickets
    assert fact.unprovable == ["AC1"]
    (line,) = HandlerQueueBackfill().handle(plan.facts).lines
    assert "proves: AC2" in line.brief
    (first,) = [each for each in line.brief if each.startswith("First:")]
    assert first.startswith("First: AC2.")
    assert first.endswith(command)
