# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket the closer or its checker could not read is held as not read: no comment, no state change, and it is the
first ticket the next run judges. A dry run sorts by and marks its own two files, so previews move on through the list and the next live run's order is left
as it was."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
    CloserRunVerdict,
)
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources_module,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    READ_ORDER_FILE,
    UNREAD_FILE,
    LiveSprintCloserSources,
    TicketReadOrder,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
    SprintCloserActivities,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    OWNER,
    UNASSIGNED_OWNER,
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
        linear=linear_client(tracker, state_dir, approved=tuple(IDS)),
        **listed(IDS),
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


@dataclass
class _RecordedOrder(TicketReadOrder):
    """The file-backed order, noting each mark asked of it."""

    log: list[tuple[str, str]] = field(default_factory=list)

    def mark(self, ticket_id: str) -> None:
        self.log.append(("mark", ticket_id))
        super().mark(ticket_id)

    def mark_unread(self, ticket_id: str) -> None:
        self.log.append(("mark_unread", ticket_id))
        super().mark_unread(ticket_id)

    def mark_read(self, ticket_id: str) -> None:
        self.log.append(("mark_read", ticket_id))
        super().mark_read(ticket_id)


class _NotedTickets(_Tickets):
    """Linear, noting each read in the same log as the marks, so their order shows."""

    def __init__(self, log: list[tuple[str, str]]) -> None:
        super().__init__()
        self.log = log

    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        self.log.append(("read", issue_id))
        return await super().get_issue(issue_id)


def _recorded(
    state_dir: Path,
) -> tuple[LiveSprintCloserSources, _NotedTickets, list[tuple[str, str]]]:
    log: list[tuple[str, str]] = []
    tracker = _NotedTickets(log)
    sources = _sources(tracker, _CountedDod(_state(_skipped(None))), state_dir)
    sources.read_order = _RecordedOrder(state_dir, log=log)
    return sources, tracker, log


def _marks(log: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [entry for entry in log if entry[0] != "read"]


def _reads(log: list[tuple[str, str]]) -> list[str]:
    return list(dict.fromkeys(ticket for kind, ticket in log if kind == "read"))


def _order_files(state_dir: Path) -> dict[str, tuple[bytes, int, int]]:
    """Each order file's bytes, time of writing and inode: a rewrite of the same bytes shows."""
    return {
        name: (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
        for name in (READ_ORDER_FILE, UNREAD_FILE)
        if (path := state_dir / name).exists()
    }


def _dry_order(state_dir: Path) -> dict[str, int]:
    """The dry runs' own numbers; the file name is spelled out so it is asserted, not imported."""
    path = state_dir / "closer-read-order.dry-run.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def _by_hand(
    sources: LiveSprintCloserSources,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    live: bool,
    named: tuple[str, ...],
) -> None:
    monkeypatch.setattr(runtime_sprint_closer, "live_sources", lambda _root: sources)
    monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", UNASSIGNED_OWNER)
    argv = ["run-once", "--omni-home", str(state_dir), *(["--live"] if live else [])]
    for ticket in named:
        argv += ["--ticket", ticket]
    runtime_sprint_closer.main(argv)


def _scheduled(
    sources: LiveSprintCloserSources,
    state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    live: bool,
    named: tuple[str, ...],
) -> None:
    plan = PLAN.model_copy(
        update={"dry_run": not live, "ticket_ids": named, "trigger": "schedule"}
    )
    activities = SprintCloserActivities(sources, CloserRunVerdict())
    for ticket in list(sources.list_tickets(plan).ticket_ids):
        activities.run_ticket(plan.model_dump_json(), ticket)


ENTRIES = [
    pytest.param(_by_hand, id="by_hand"),
    pytest.param(_scheduled, id="scheduled"),
]
# What an earlier live run refused, what the preview is refused, and the tickets the preview names.
PREVIEWS = [
    pytest.param(set(), set(), (), id="reads_well"),
    pytest.param(set(), {"OMN-3"}, (), id="refused_read"),
    pytest.param({"OMN-2"}, set(), (), id="read_again_after_a_refusal"),
    pytest.param({"OMN-2"}, set(), ("OMN-2",), id="named_tickets_only"),
]


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize(("refused_before", "refused_now", "named"), PREVIEWS)
def test_unread_ticket_dry_run_keeps_the_reading_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: Any,
    refused_before: set[str],
    refused_now: set[str],
    named: tuple[str, ...],
) -> None:
    sources, tracker, log = _recorded(tmp_path)
    tracker.refused = refused_before
    for ticket in ("OMN-1", "OMN-2", "OMN-3") if refused_before else ("OMN-1", "OMN-3"):
        sources.run_ticket(PLAN, ticket)
    order, files = list(sources.list_tickets(PLAN).ticket_ids), _order_files(tmp_path)
    assert order != IDS
    tracker.refused = refused_now
    log.clear()

    entry(sources, tmp_path, monkeypatch, live=False, named=named)

    # the preview read its tickets in its own order and left the live files byte for byte
    assert _reads(log) == (list(named) or IDS)
    assert set(_dry_order(tmp_path)) == set(_reads(log))
    assert _order_files(tmp_path) == files

    tracker.refused = set()
    log.clear()
    entry(sources, tmp_path, monkeypatch, live=True, named=())

    assert _reads(log) == order


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("named", [(), ("OMN-3",)], ids=["all", "named"])
def test_unread_ticket_dry_run_keeps_the_reading_order_of_an_empty_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: Any,
    named: tuple[str, ...],
) -> None:
    sources, tracker, log = _recorded(tmp_path)
    tracker.refused = {"OMN-3"}

    entry(sources, tmp_path, monkeypatch, live=False, named=named)

    assert _reads(log) == (list(named) or IDS)
    assert set(_dry_order(tmp_path)) == set(_reads(log))
    assert _order_files(tmp_path) == {}


@pytest.mark.parametrize("entry", ENTRIES)
def test_unread_ticket_dry_run_keeps_the_reading_order_while_a_live_run_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: Any
) -> None:
    sources, tracker, log = _recorded(tmp_path)
    tracker.refused = {"OMN-2"}

    entry(sources, tmp_path, monkeypatch, live=True, named=("OMN-1", "OMN-2"))

    # progress is noted before the read, a good read clears the mark, an unreadable ticket keeps its turn
    first = [kind for kind, ticket in log if ticket == "OMN-1"]
    assert first[:3] == ["mark", "read", "mark_read"]
    assert [kind for kind, ticket in log if ticket == "OMN-2"] == [
        "mark",
        "read",
        "mark_unread",
    ]
    assert sources.list_tickets(PLAN).ticket_ids[0] == "OMN-2"

    tracker.refused = set()
    entry(sources, tmp_path, monkeypatch, live=True, named=("OMN-2",))

    assert json.loads((tmp_path / UNREAD_FILE).read_text()) == {}


SEVEN = [f"OMN-{number}" for number in range(1, 8)]
DRY = PLAN.model_copy(update={"dry_run": True})


def _seven(state_dir: Path, tracker: _Tickets | None = None) -> LiveSprintCloserSources:
    """A new worker over the same state folder, listing seven tickets."""
    sources = _sources(tracker or _Tickets(), _CountedDod(passing()), state_dir)
    _wire_list(sources, SEVEN)
    return sources


@pytest.fixture(autouse=True)
def _untyped_choice_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stand-in list holds bare ids, so the typed choice request is replaced for this file."""
    from types import SimpleNamespace

    from omnimarket.nodes.node_sprint_closer_effect.handlers import (
        sprint_closer_sources,
    )

    monkeypatch.setattr(sprint_closer_sources, "ModelTicketChoiceRequest", SimpleNamespace)


def _wire_list(sources: LiveSprintCloserSources, ids: object) -> None:
    """The joined list is a folder read and a choice (OMN-28333); this stands in for both, sorting by the run's numbers."""
    from types import SimpleNamespace

    sources.ticket_list_dir = "stand-in"
    sources.ticket_list = SimpleNamespace(
        handle=lambda _r: SimpleNamespace(snapshot=list(ids), unread=None, written_at=None)
    )
    sources.ticket_choice = SimpleNamespace(
        handle=lambda r: SimpleNamespace(
            ticket_ids=tuple(sorted(r.snapshot, key=lambda i: r.read_numbers.get(i, 0))),
            listed=len(r.snapshot),
            left_out={},
        )
    )


def _run(
    sources: LiveSprintCloserSources, plan: ModelSprintCloserPlan, places: int = 3
) -> list[str]:
    """One run that stops at its budget after ``places`` tickets."""
    tickets = list(sources.list_tickets(plan).ticket_ids)[:places]
    for ticket in tickets:
        sources.run_ticket(plan, ticket)
    return tickets


def test_dry_runs_move_on_through_the_list(tmp_path: Path) -> None:
    # each run is a new worker: progress comes from the state folder alone
    first, second, third = (_run(_seven(tmp_path), DRY) for _ in range(3))

    assert len(set(first + second)) == 6, "a ticket was read twice before all once"
    assert third[0] == next(t for t in SEVEN if t not in first + second)
    assert set(first + second + third) == set(SEVEN)


def test_dry_run_order_and_live_order_never_touch_each_other(tmp_path: Path) -> None:
    assert _run(_seven(tmp_path), PLAN) == SEVEN[:3]
    live_files = _order_files(tmp_path)
    live_order = list(_seven(tmp_path).list_tickets(PLAN).ticket_ids)

    # no dry-run file yet: the listing's order, not where the live run ended
    assert list(_seven(tmp_path).list_tickets(DRY).ticket_ids) == SEVEN
    for _ in range(3):
        _run(_seven(tmp_path), DRY)

    assert _order_files(tmp_path) == live_files
    assert list(_seven(tmp_path).list_tickets(PLAN).ticket_ids) == live_order


def test_dry_run_unread_ticket_is_first_for_dry_runs_only(tmp_path: Path) -> None:
    tracker = _Tickets()
    tracker.refused = {"OMN-2"}
    _run(_seven(tmp_path, tracker), DRY)

    assert list(_seven(tmp_path).list_tickets(DRY).ticket_ids)[0] == "OMN-2"
    assert list(_seven(tmp_path).list_tickets(PLAN).ticket_ids) == SEVEN
    assert _order_files(tmp_path) == {}


def test_dry_run_order_ignores_a_ticket_that_left_the_list(tmp_path: Path) -> None:
    (tmp_path / "closer-read-order.dry-run.json").write_text(
        json.dumps({"OMN-99": 1, "OMN-1": 2})
    )

    assert list(_seven(tmp_path).list_tickets(DRY).ticket_ids) == [*SEVEN[1:], "OMN-1"]


def test_broken_dry_run_file_is_refused_by_name_and_leaves_live_runs_alone(
    tmp_path: Path,
) -> None:
    (tmp_path / "closer-read-order.dry-run.json").write_text("{broken")

    with pytest.raises(RuntimeError, match=r"closer-read-order\.dry-run\.json"):
        list(_seven(tmp_path).list_tickets(DRY).ticket_ids)
    assert _run(_seven(tmp_path), PLAN) == SEVEN[:3]


def test_broken_live_files_do_not_stop_a_dry_run(tmp_path: Path) -> None:
    (tmp_path / READ_ORDER_FILE).write_text("{broken")
    (tmp_path / UNREAD_FILE).write_text("{broken")

    assert _run(_seven(tmp_path), DRY) == SEVEN[:3]
    assert _run(_seven(tmp_path), DRY) == SEVEN[3:6]
    assert (tmp_path / READ_ORDER_FILE).read_text() == "{broken"


def test_named_tickets_keep_their_order_and_mark_the_dry_files_only(
    tmp_path: Path,
) -> None:
    plan = DRY.model_copy(update={"ticket_ids": ("OMN-3", "OMN-1")})

    assert _run(_seven(tmp_path), plan) == ["OMN-3", "OMN-1"]
    assert _dry_order(tmp_path) == {"OMN-3": 1, "OMN-1": 2}
    assert _order_files(tmp_path) == {}


@pytest.mark.parametrize("cause", ["refused_reread", "unread_verification"])
def test_dry_run_late_unread_ticket_comes_first_again(
    tmp_path: Path, cause: str
) -> None:
    tracker = _Tickets()
    if cause == "refused_reread":
        tracker.reads_left, dod = 1, _CountedDod(_state(BEHIND), passing())
    else:
        dod = _CountedDod(_state(_skipped("ticket_unavailable")))
    sources = _sources(tracker, dod, tmp_path)

    assert sources.run_ticket(DRY, "OMN-2").unread_reason

    assert list(_sources(_Tickets(), dod, tmp_path).list_tickets(DRY).ticket_ids)[0] == "OMN-2"
    assert _order_files(tmp_path) == {}


def test_dry_run_cut_between_mark_and_read_sends_the_ticket_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = _seven(tmp_path)

    def cut(_ticket: str) -> None:
        raise OSError("worker ended")

    monkeypatch.setattr(sources.linear, "read_issue", cut)

    with pytest.raises(OSError, match="worker ended"):
        sources.run_ticket(DRY, "OMN-1")

    assert list(_seven(tmp_path).list_tickets(DRY).ticket_ids) == [*SEVEN[1:], "OMN-1"]


def test_dry_run_cut_between_read_and_mark_read_keeps_the_ticket_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = _Tickets()
    tracker.refused = {"OMN-1"}
    _seven(tmp_path, tracker).run_ticket(DRY, "OMN-1")

    def cut(_self: TicketReadOrder, _ticket: str) -> None:
        raise OSError("worker ended")

    monkeypatch.setattr(TicketReadOrder, "mark_read", cut)
    with pytest.raises(OSError, match="worker ended"):
        _seven(tmp_path).run_ticket(DRY, "OMN-1")

    assert list(_seven(tmp_path).list_tickets(DRY).ticket_ids)[0] == "OMN-1"


def test_dry_run_places_marking_at_once_lose_no_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = sources_module.write_state

    def slow_write(path: Path, data: Mapping[str, object]) -> None:
        threading.Event().wait(0.02)  # time.sleep is stubbed out here
        write(path, data)

    monkeypatch.setattr(sources_module, "write_state", slow_write)
    sources = _seven(tmp_path)

    with ThreadPoolExecutor(max_workers=len(SEVEN)) as places:
        list(places.map(lambda t: sources.run_ticket(DRY, t), SEVEN))

    assert sorted(_dry_order(tmp_path).values()) == list(range(1, 8))


def _live_bytes(state_dir: Path) -> dict[str, bytes]:
    return {name: entry[0] for name, entry in _order_files(state_dir).items()}


def _previewed_and_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: Any
) -> tuple[Path, Path]:
    """Two state folders with the same live run; one then has two previews: the
    first is refused OMN-2 and OMN-3, the second reads OMN-3 and no other."""
    previewed, control = tmp_path / "previewed", tmp_path / "control"
    for folder in (previewed, control):
        folder.mkdir()
        sources, tracker, _ = _recorded(folder)
        tracker.refused = {"OMN-4"}
        entry(sources, folder, monkeypatch, live=True, named=())
    sources, tracker, _ = _recorded(previewed)
    tracker.refused = {"OMN-2", "OMN-3"}
    entry(sources, previewed, monkeypatch, live=False, named=())
    tracker.refused = set()
    entry(sources, previewed, monkeypatch, live=False, named=("OMN-3",))
    return previewed, control


@pytest.mark.parametrize("entry", ENTRIES)
def test_dry_run_keeps_its_own_order_and_leaves_the_live_unread_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: Any
) -> None:
    previewed, control = _previewed_and_control(tmp_path, monkeypatch, entry)

    assert _live_bytes(previewed) == _live_bytes(control)

    reads = []
    for folder in (previewed, control):
        sources, _, log = _recorded(folder)
        entry(sources, folder, monkeypatch, live=True, named=())
        reads.append(_reads(log))
    assert reads[0] == reads[1]
    assert _live_bytes(previewed) == _live_bytes(control)


@pytest.mark.parametrize("entry", ENTRIES)
def test_dry_run_keeps_its_own_order_with_its_other_unread_ticket_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: Any
) -> None:
    previewed, _ = _previewed_and_control(tmp_path, monkeypatch, entry)
    sources, _, log = _recorded(previewed)

    entry(sources, previewed, monkeypatch, live=False, named=())

    assert _reads(log)[0] == "OMN-2"
