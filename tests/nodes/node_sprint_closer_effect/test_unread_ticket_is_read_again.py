# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket the closer or its checker could not read is held as not read: no comment, no state change, and it is the
first ticket the next run judges."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    TicketReadOrder,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    OWNER,
    AllowingCloseout,
    Dod,
    Linear,
    linear_client,
    one_criterion,
    passing,
)
from tests.nodes.node_sprint_closer_effect.listed_seam import listed

pytestmark = pytest.mark.unit

IDS = ["OMN-1", "OMN-2", "OMN-3", "OMN-4"]
PLAN = ModelSprintCloserPlan(
    owner_assignees=(OWNER,), actor="test (none)", dry_run=False
)
COMMENTS = "closer-comments.json"


class _Tickets(Linear):
    """Linear, which refuses the reads of the tickets in ``refused``, or every read after ``reads_left``."""

    def __init__(self) -> None:
        super().__init__(one_criterion())
        self.refused: set[str] = set()
        self.reads_left: int | None = None

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        if self.reads_left is not None:
            if self.reads_left == 0:
                raise RuntimeError("rate limited")
            self.reads_left -= 1
        if issue_id in self.refused:
            raise RuntimeError("rate limited")
        return await super().get_issue(issue_id)


class _CountedDod(Dod):
    """Answers each read with the next state document; the last one repeats."""

    def __init__(self, *states: dict[str, Any]) -> None:
        super().__init__(states[0])
        self.states = list(states)
        self.calls: list[str] = []
        self.crash = False

    def run(self, ticket_id: str, deadline: float | None = None) -> Any:
        self.calls.append(ticket_id)
        if self.crash:
            raise RuntimeError("dod_verify crashed")
        self.state = self.states[min(len(self.calls), len(self.states)) - 1]
        return super().run(ticket_id, deadline)


def _state(*checks: dict[str, Any], cause: str | None = None) -> dict[str, Any]:
    state = passing()
    state["unresolved_cause"] = cause
    if checks:
        state["checks"] = list(checks)
    return state


def _skipped(cause: str | None, message: str = "") -> dict[str, Any]:
    return {
        "evidence_id": "c1",
        "status": "skipped",
        "unverifiable_cause": cause,
        "message": message,
        "binds_ac": ["AC1"],
    }


FAILED = {"evidence_id": "c2", "status": "failed", "message": "assertion"}
PAST_LIMIT = _skipped(
    "gate_phase_bound_exceeded",
    "GATE_PHASE_BOUND_EXCEEDED: phase=ticket_read elapsed=60.0s bound=60s.",
)
BEHIND = _skipped("product_clone_stale", "PRODUCT_CLONE_NOT_FRESH: behind 1")


@pytest.fixture(autouse=True)
def _write_node_admits_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER)
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)


def _sources(
    tracker: _Tickets, dod: _CountedDod, state_dir: Path
) -> LiveSprintCloserSources:
    return LiveSprintCloserSources(
        linear=linear_client(tracker, state_dir),
        read_list=listed(IDS),
        dod=cast(Any, dod),
        closeout=AllowingCloseout(),
        read_order=TicketReadOrder(state_dir),
    )


def _assert_unread(outcome: ModelTicketOutcome, tracker: _Tickets) -> None:
    assert outcome.unread_reason
    assert outcome.action is EnumCloserAction.NO_CHANGE
    assert not outcome.commented
    assert outcome.state_set is None
    assert tracker.writes == []


def test_unread_ticket_is_read_again_refused_read_writes_nothing(
    tmp_path: Path,
) -> None:
    (tmp_path / COMMENTS).write_text(json.dumps({"OMN-2": "earlier"}))
    tracker, dod = _Tickets(), _CountedDod(passing())
    tracker.refused = {"OMN-2"}

    outcome = _sources(tracker, dod, tmp_path).run_ticket(PLAN, "OMN-2")

    _assert_unread(outcome, tracker)
    assert "read failed" in str(outcome.unread_reason)
    assert dod.calls == []
    assert json.loads((tmp_path / COMMENTS).read_text()) == {"OMN-2": "earlier"}


def test_unread_ticket_is_read_again_first_then_takes_its_ordinary_place(
    tmp_path: Path,
) -> None:
    tracker, dod = _Tickets(), _CountedDod(_state(_skipped(None)))
    sources = _sources(tracker, dod, tmp_path)
    sources.run_ticket(PLAN, "OMN-1")
    tracker.refused = {"OMN-2"}
    sources.run_ticket(PLAN, "OMN-2")
    sources.run_ticket(PLAN, "OMN-3")

    # a new process over the same state folder; OMN-4 was never read
    later = _sources(tracker, dod, tmp_path)
    assert list(later.list_tickets(PLAN).ticket_ids) == [
        "OMN-2",
        "OMN-4",
        "OMN-1",
        "OMN-3",
    ]

    tracker.refused = set()
    assert later.run_ticket(PLAN, "OMN-2").unread_reason is None
    assert list(later.list_tickets(PLAN).ticket_ids) == [
        "OMN-4",
        "OMN-1",
        "OMN-3",
        "OMN-2",
    ]


def test_unread_ticket_is_read_again_longest_ago_ahead(tmp_path: Path) -> None:
    tracker = _Tickets()
    sources = _sources(tracker, _CountedDod(passing()), tmp_path)
    tracker.refused = {"OMN-1", "OMN-3"}
    sources.run_ticket(PLAN, "OMN-3")
    sources.run_ticket(PLAN, "OMN-1")

    assert list(sources.list_tickets(PLAN).ticket_ids) == [
        "OMN-3",
        "OMN-1",
        "OMN-2",
        "OMN-4",
    ]

    sources.run_ticket(PLAN, "OMN-3")
    assert list(sources.list_tickets(PLAN).ticket_ids) == [
        "OMN-1",
        "OMN-3",
        "OMN-2",
        "OMN-4",
    ]


def test_unread_ticket_is_read_again_when_the_read_after_the_wait_is_refused(
    tmp_path: Path,
) -> None:
    tracker, dod = _Tickets(), _CountedDod(_state(BEHIND), passing())
    tracker.reads_left = 1
    sources = _sources(tracker, dod, tmp_path)

    outcome = sources.run_ticket(PLAN, "OMN-2")

    assert len(dod.calls) == 2
    _assert_unread(outcome, tracker)
    assert sources.list_tickets(PLAN).ticket_ids[0] == "OMN-2"


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(
            _state(_skipped(None), cause="ticket_unavailable"), id="run_cause"
        ),
        pytest.param(_state(_skipped("ticket_unavailable")), id="check_cause"),
        pytest.param(
            _state(_skipped("ticket_unavailable"), FAILED),
            id="check_cause_beside_failed",
        ),
        pytest.param(_state(PAST_LIMIT), id="past_limit_after_last_try"),
    ],
)
def test_unread_ticket_is_read_again_when_only_the_checker_could_not_read_it(
    tmp_path: Path, state: dict[str, Any]
) -> None:
    tracker, dod = _Tickets(), _CountedDod(state)
    sources = _sources(tracker, dod, tmp_path)

    outcome = sources.run_ticket(PLAN, "OMN-2")

    _assert_unread(outcome, tracker)
    assert outcome.assignee == OWNER
    assert sources.list_tickets(PLAN).ticket_ids[0] == "OMN-2"


def test_unread_ticket_is_read_again_but_a_read_ticket_keeps_its_answer(
    tmp_path: Path,
) -> None:
    tracker = _Tickets()
    sources = _sources(tracker, _CountedDod(_state(FAILED)), tmp_path)

    outcome = sources.run_ticket(PLAN, "OMN-1")

    assert outcome.unread_reason is None
    assert outcome.action is EnumCloserAction.COMMENT_MISSING
    assert outcome.commented
    assert tracker.writes == ["comment"]
    assert list(sources.list_tickets(PLAN).ticket_ids) == [
        "OMN-2",
        "OMN-3",
        "OMN-4",
        "OMN-1",
    ]


def test_unread_ticket_is_read_again_not_a_crashed_checker_which_goes_back(
    tmp_path: Path,
) -> None:
    tracker, dod = _Tickets(), _CountedDod(passing())
    sources = _sources(tracker, dod, tmp_path)
    tracker.refused = {"OMN-1"}
    sources.run_ticket(PLAN, "OMN-1")
    tracker.refused = set()
    dod.crash = True

    with pytest.raises(RuntimeError, match="dod_verify crashed"):
        sources.run_ticket(PLAN, "OMN-1")

    assert list(sources.list_tickets(PLAN).ticket_ids) == [
        "OMN-2",
        "OMN-3",
        "OMN-4",
        "OMN-1",
    ]


def test_unread_ticket_is_read_again_from_a_state_folder_of_an_earlier_run(
    tmp_path: Path,
) -> None:
    (tmp_path / "closer-read-order.json").write_text(json.dumps({"OMN-1": 1}))
    sources = _sources(_Tickets(), _CountedDod(passing()), tmp_path)

    assert list(sources.list_tickets(PLAN).ticket_ids) == [
        "OMN-2",
        "OMN-3",
        "OMN-4",
        "OMN-1",
    ]


def test_unread_ticket_is_read_again_and_run_once_exits_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _Tickets()
    tracker.refused = {"OMN-1"}
    sources = _sources(tracker, _CountedDod(passing()), tmp_path)
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _root: sources)
    argv = ["run-once", "--omni-home", str(tmp_path), "--ticket", "OMN-1"]

    assert runtime_sprint_closer.main(argv) == 1
    tracker.refused = set()
    assert runtime_sprint_closer.main(argv) == 0


def test_unread_ticket_is_read_again_when_a_later_checker_read_cannot_read_it(
    tmp_path: Path,
) -> None:
    no_contract = {"evidence_id": "contract", "status": "skipped"}
    tracker = _Tickets()
    dod = _CountedDod(_state(BEHIND), _state(no_contract, cause="ticket_unavailable"))

    outcome = _sources(tracker, dod, tmp_path).run_ticket(PLAN, "OMN-2")

    assert len(dod.calls) == 2
    _assert_unread(outcome, tracker)
