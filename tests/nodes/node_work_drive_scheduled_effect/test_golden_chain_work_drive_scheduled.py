# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cases of node_work_drive_scheduled_effect: the list of changes waiting for a next step, on the runtime tick."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.models.lane_settlement import ModelHostRuns
from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
    ModelPrStatePageResult,
)
from omnimarket.models.pr_state.model_pr_state_projection_page import (
    ModelPrStateProjectionPage,
    ModelPrStateProjectionRefusal,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.handlers.handler_work_drive_scheduled import (
    HandlerWorkDriveScheduled,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models import (
    ModelWorkDriveScheduleOverlay,
    ModelWorkDriveSteps,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 30, 21, 0, tzinfo=UTC)
HEAD = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_work_drive_scheduled_effect/contract.yaml"
)


def line(stamp: str, kind: str, lane: str, *cells: str) -> str:
    return " | ".join(
        (f"2026-12-30T{stamp}Z", kind, f"lane={lane}", *cells, "a sentence")
    )


def end(pr: str, stamp: str = "20:22:40", lane: str = "build-one") -> str:
    return line(
        stamp,
        "TERMINAL",
        lane,
        "ticket=OMN-1",
        "outcome=done",
        f"pr={pr}",
        f"head={HEAD}",
    )


def change_row(
    number: int, repo: str = "example-org/alpha", **changes: object
) -> ModelPrStateRow:
    values: dict[str, object] = {
        "repo": repo,
        "pr_number": number,
        "state": "open",
        "head_sha": HEAD,
        "base": "dev",
        "head_ref": "work",
        "title": "a draft",
        "draft": True,
        "author": "writer",
        "author_is_bot": False,
        "labels": [],
        "armed": False,
        "queued": False,
        "watcher_class": "draft",
        "required_verdict": "NONE",
        "red_contexts": [],
        "pending_contexts": [],
        "ci_read_at": "",
        "merged_at": "",
        "observed_at": NOW,
    }
    values.update(changes)
    return ModelPrStateRow.model_validate(values)


class FailingPage(InMemoryLedger):
    """A record whose pages of one row type cannot be read."""

    def __init__(self, lines: Sequence[str], failing: str) -> None:
        super().__init__(lines)
        self.failing = failing
        self.queries: list[ModelLedgerQuery] = []

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        self.queries.append(query)
        if query.row_type == self.failing:
            return ModelLedgerRead(error="page-down")
        return super().read(query)


class Client:
    def close(self) -> None:
        return None


class Source:
    def __init__(
        self, answer: ModelPrStateProjectionPage | ModelPrStateProjectionRefusal
    ) -> None:
        self.answer = answer

    def handle(self, request: ModelPrStatePageRequest) -> ModelPrStatePageResult:
        return ModelPrStatePageResult(result=self.answer)


def page(*rows: ModelPrStateRow) -> ModelPrStateProjectionPage:
    return ModelPrStateProjectionPage(topic="t", rows=rows, truncated=False)


def overlay_declaration() -> ModelWorkDriveScheduleOverlay:
    return ModelWorkDriveScheduleOverlay(
        job_id="work_drive",
        run_interval_seconds=900,
        grace_seconds=0,
        window_seconds=172800,
        ended_with_draft=frozenset({"done"}),
        repositories=("example-org/alpha", "example-org/beta"),
        ledger_read=ModelCommandLedgerReadRoute(
            route="command", command_env="UNUSED", timeout_seconds=1, row_limit=1
        ),
    )


def node(
    ledger: InMemoryLedger,
    seen: ModelPrStateProjectionPage | ModelPrStateProjectionRefusal,
    workers: tuple[ModelHostRuns, ...] = (ModelHostRuns(host="h1"),),
) -> HandlerWorkDriveScheduled:
    return HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            "node_work_drive_scheduled_effect", declaration=overlay_declaration()
        ),
        row_source=lambda _route, _environ: ledger,
        page_source=lambda _client: Source(seen),
        open_client=lambda _url: Client(),
        address={"projection_api_url": "projection.invalid"},
        clock=lambda: NOW,
        read_workers=lambda _environ: workers,
    )


def tick(at: datetime = NOW) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=UUID(int=2),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=UUID(int=3),
        scheduler_id="scheduler",
        tick_interval_ms=1000,
    )


def run(
    handler: HandlerWorkDriveScheduled, at: datetime = NOW
) -> tuple[ModelScheduleRunEvent, ModelWorkDriveSteps]:
    result = handler.handle(tick(at))
    assert isinstance(result, tuple)
    event, steps = result
    assert isinstance(event, ModelScheduleRunEvent)
    assert isinstance(steps, ModelWorkDriveSteps)
    return event, steps


def test_work_drive_next_step_list_names_owner_and_id() -> None:
    event, steps = run(node(InMemoryLedger([end("alpha#7")]), page(change_row(7))))
    (step,) = steps.changes
    assert (step.repository, step.number, step.head) == ("example-org/alpha", 7, HEAD)
    assert (step.reason, step.owner, step.due) == ("reader_due", "reader", True)
    assert (step.writer, step.since) == ("build-one", "2026-12-30T20:22:40Z")
    assert step.obligation_id is not None
    assert len(step.obligation_id) == 64
    assert steps.counts == {"reader_due": 1}
    assert event.outcome == "completed"
    assert "reader_due=1" in event.detail
    assert steps.window_start == NOW - timedelta(days=2)


def test_work_drive_next_step_same_input_gives_the_same_list_and_ids() -> None:
    lines = [end("alpha#7"), end("beta#3", stamp="19:00:00")]
    seen = page(change_row(7), change_row(3, "example-org/beta"))
    first = run(node(InMemoryLedger(lines), seen))[1]
    again = run(node(InMemoryLedger(list(reversed(lines))), seen))[1]
    assert first == again
    assert [s.number for s in first.changes] == [3, 7]


def test_work_drive_next_step_id_ignores_the_clock() -> None:
    lines = [end("alpha#7")]
    early = run(node(InMemoryLedger(lines), page(change_row(7))))[1]
    later_at = NOW + timedelta(seconds=60)
    later = run(
        node(InMemoryLedger(lines), page(change_row(7, observed_at=later_at))),
        later_at,
    )[1]
    assert early.changes[0].obligation_id == later.changes[0].obligation_id


def test_work_drive_next_step_tick_inside_the_interval_returns_nothing() -> None:
    handler = node(InMemoryLedger([end("alpha#7")]), page(change_row(7)))
    run(handler)
    inside = handler.handle(tick(NOW + timedelta(seconds=899)))
    assert inside is None
    run(handler, NOW + timedelta(seconds=900))


@pytest.mark.parametrize("failing", ["CLAIM", "TERMINAL"])
def test_work_drive_unread_is_named_failed_page_ends_the_pass(failing: str) -> None:
    ledger = FailingPage([end("alpha#7")], failing)
    result = node(ledger, page(change_row(7))).handle(tick())
    assert isinstance(result, ModelScheduleRunEvent)
    assert result.outcome == "failed"
    assert "unread" in result.detail


@pytest.mark.parametrize("failing", ["HOLD", "RELEASE"])
def test_work_drive_unread_is_named_holds_make_the_change_unread(failing: str) -> None:
    ledger = FailingPage([end("alpha#7")], failing)
    event, steps = run(node(ledger, page(change_row(7))))
    assert [(s.reason, s.owner) for s in steps.changes] == [
        ("change_unread", "observer")
    ]
    assert "holds=unread" in event.detail


def test_work_drive_unread_is_named_one_unread_change_stops_no_other() -> None:
    lines = [end("alpha#7"), end("beta#3", stamp="19:00:00"), end("alpha#8")]
    stale = NOW - timedelta(seconds=3600)
    seen = page(change_row(7), change_row(8, observed_at=stale))
    steps = run(node(InMemoryLedger(lines), seen))[1]
    assert {(s.repository, s.number): s.reason for s in steps.changes} == {
        ("example-org/alpha", 7): "reader_due",
        ("example-org/alpha", 8): "change_unread",
        ("example-org/beta", 3): "change_unread",
    }
    assert steps.counts == {"change_unread": 2, "reader_due": 1}


def test_work_drive_unread_is_named_refused_state_lists_every_change() -> None:
    refusal = ModelPrStateProjectionRefusal(
        status_code=0, error="projection_unreachable"
    )
    event, steps = run(node(InMemoryLedger([end("alpha#7")]), refusal))
    assert [s.reason for s in steps.changes] == ["change_unread"]
    assert "state=projection_unreachable" in event.detail


def test_work_drive_unread_is_named_invalid_address_record() -> None:
    handler = HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            "node_work_drive_scheduled_effect", declaration=overlay_declaration()
        ),
        row_source=lambda _route, _environ: InMemoryLedger([end("alpha#7")]),
        address={},
    )
    event, steps = run(handler)
    assert [s.reason for s in steps.changes] == ["change_unread"]
    assert "state=projection_address_unread" in event.detail


def test_work_drive_unread_is_named_repository_not_declared() -> None:
    steps = run(node(InMemoryLedger([end("gamma#2")]), page()))[1]
    assert [(s.repository, s.reason) for s in steps.changes] == [
        ("gamma", "change_unread")
    ]


def test_work_drive_state_from_rows_head_in_the_sentence_is_not_read() -> None:
    silent = (
        "2026-12-30T20:22:40Z | TERMINAL | lane=build-one | outcome=done | "
        f"pr=alpha#7 | ended at head {HEAD}"
    )
    steps = run(node(InMemoryLedger([silent]), page(change_row(7))))[1]
    assert steps.changes == ()
    assert steps.counts == {"no_head": 1}


@pytest.mark.parametrize("head", ["a1b2c3", "not-hex-at-all", "a" * 41])
def test_work_drive_state_from_rows_bad_head_cell_is_no_head(head: str) -> None:
    row = line("20:22:40", "TERMINAL", "build-one", "pr=alpha#7", f"head={head}")
    steps = run(node(InMemoryLedger([row]), page(change_row(7))))[1]
    assert steps.counts == {"no_head": 1}


def test_work_drive_next_step_refused_reading_goes_to_the_writer() -> None:
    refused = line(
        "20:30:00",
        "TERMINAL",
        "read-one",
        "outcome=done",
        "pr=alpha#7",
        f"head={HEAD}",
        "verdict=refused",
    )
    steps = run(node(InMemoryLedger([end("alpha#7"), refused]), page(change_row(7))))[1]
    assert [(s.reason, s.owner, s.due) for s in steps.changes] == [
        ("refused", "writer", False)
    ]


def test_work_drive_state_from_rows_claim_of_an_ended_lane_does_not_count() -> None:
    claim = line("20:30:00", "CLAIM", "read-one", "ticket=OMN-1")
    closing = line(
        "20:40:00", "TERMINAL", "read-one", "ticket=OMN-1", "outcome=blocked"
    )
    steps = run(
        node(InMemoryLedger([end("alpha#7"), claim, closing]), page(change_row(7)))
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("reader_due", True)]


def test_work_drive_state_from_rows_claim_of_a_running_lane_counts() -> None:
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "host=h1",
        "run=rlane-read-one-1",
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), claim]),
            page(change_row(7)),
            (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),),
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("claimed", False)]


def test_work_drive_state_from_rows_accepted_head_is_not_carried_to_a_new_head() -> (
    None
):
    accepted = line(
        "20:30:00",
        "TERMINAL",
        "read-one",
        "outcome=done",
        "pr=alpha#7",
        f"head={HEAD}",
        "verdict=accepted",
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), accepted]),
            page(change_row(7, head_sha="f" * 40)),
        )
    )[1]
    assert [(s.reason, s.owner) for s in steps.changes] == [("head_moved", "reader")]


def test_work_drive_state_from_rows_claim_of_the_ticket_counts() -> None:
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "host=h1",
        "run=rlane-read-one-1",
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), claim]),
            page(change_row(7)),
            (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),),
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("claimed", False)]


def test_work_drive_state_from_rows_claim_of_another_ticket_does_not_count() -> None:
    claim = line("20:30:00", "CLAIM", "read-one", "ticket=OMN-2")
    steps = run(node(InMemoryLedger([end("alpha#7"), claim]), page(change_row(7))))[1]
    assert [s.reason for s in steps.changes] == ["reader_due"]


@pytest.mark.parametrize(
    "hold",
    [
        "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | pr=alpha#7 | wait",
        "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | repo=alpha | wait",
    ],
)
def test_work_drive_next_step_hold_and_its_release(hold: str) -> None:
    release = "2026-12-30T20:50:00Z | RELEASE | lane=owner | re=h1 | go"
    held = run(node(InMemoryLedger([end("alpha#7"), hold]), page(change_row(7))))[1]
    assert [(s.reason, s.owner) for s in held.changes] == [("held", "holder")]
    freed = run(
        node(InMemoryLedger([end("alpha#7"), hold, release]), page(change_row(7)))
    )[1]
    assert [s.reason for s in freed.changes] == ["reader_due"]


def test_work_drive_next_step_published_topics_are_the_declared_ones() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    published = {
        entry["event_type"]: entry["topic"] for entry in contract["published_events"]
    }
    handler = node(InMemoryLedger([end("alpha#7")]), page(change_row(7)))
    topics = [published[type(event).__name__] for event in run(handler)]
    assert topics == [
        "onex.evt.omnimarket.schedule-run.v1",
        "onex.evt.omnimarket.work-drive-steps.v1",
    ]
    assert contract["event_bus"]["publish_topics"] == topics


AT = datetime(2026, 12, 30, 22, 30, tzinfo=UTC)
DEAD_UNIT_CLAIM = (
    "2026-12-30T21:53:43Z | CLAIM | lane=q-secretpol28116-2155 | ticket=OMN-28116 "
    "| actor=script:onex-remote-lane | host=h1 | run=rlane-q-secretpol28116-2155-188b37 "
    "| a sentence"
)
WRITER_END = (
    f"2026-12-30T14:18:40Z | TERMINAL | lane=q-unmoved3004-0845 | ticket=OMN-28116 "
    f"| outcome=done | pr=alpha#7 | head={HEAD} | a sentence"
)


def test_work_drive_state_from_rows_claim_of_a_dead_worker_holds_nothing() -> None:
    steps = run(
        node(
            InMemoryLedger([WRITER_END, DEAD_UNIT_CLAIM]),
            page(change_row(7, observed_at=AT)),
            (ModelHostRuns(host="h1"),),
        ),
        AT,
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("reader_due", True)]


def test_work_drive_state_from_rows_claim_with_no_worker_holds_nothing() -> None:
    claim = (
        "2026-12-30T21:53:43Z | CLAIM | lane=session-lane | ticket=OMN-28116 "
        "| a sentence"
    )
    steps = run(
        node(
            InMemoryLedger([WRITER_END, claim]),
            page(change_row(7, observed_at=AT)),
            (ModelHostRuns(host="h1"),),
        ),
        AT,
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("reader_due", True)]


def test_work_drive_state_from_rows_claim_of_a_running_worker_holds() -> None:
    steps = run(
        node(
            InMemoryLedger([WRITER_END, DEAD_UNIT_CLAIM]),
            page(change_row(7, observed_at=AT)),
            (ModelHostRuns(host="h2", live=("rlane-q-secretpol28116-2155-188b37",)),),
        ),
        AT,
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("claimed", False)]


def test_work_drive_unread_is_named_claim_on_an_unread_host() -> None:
    steps = run(
        node(
            InMemoryLedger([WRITER_END, DEAD_UNIT_CLAIM]),
            page(change_row(7, observed_at=AT)),
            (ModelHostRuns(host="h1", unread="exit 255"),),
        ),
        AT,
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("change_unread", False)]


def test_work_drive_state_from_rows_claim_of_a_lane_that_ended_holds_nothing() -> None:
    """The run is still listed as live, but the lane wrote its end after the claim.

    A second claim that is still open makes the pass read the hosts at all.
    """
    other = line(
        "20:35:00",
        "CLAIM",
        "read-two",
        "ticket=OMN-2",
        "host=h1",
        "run=rlane-read-two-1",
    )
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "host=h1",
        "run=rlane-read-one-1",
    )
    closing = line(
        "20:40:00", "TERMINAL", "read-one", "ticket=OMN-1", "outcome=blocked"
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), claim, other, closing]),
            page(change_row(7)),
            (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),),
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("reader_due", True)]


def test_work_drive_next_step_release_of_another_hold_lifts_nothing() -> None:
    hold = "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | pr=alpha#7 | wait"
    other = "2026-12-30T20:50:00Z | RELEASE | lane=owner | re=h2 | go"
    steps = run(
        node(InMemoryLedger([end("alpha#7"), hold, other]), page(change_row(7)))
    )[1]
    assert [(s.reason, s.owner) for s in steps.changes] == [("held", "holder")]


def test_work_drive_next_step_hold_on_a_surface_holds_no_change() -> None:
    hold = (
        "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | repo=alpha "
        "| surface=lab-slot | wait"
    )
    steps = run(node(InMemoryLedger([end("alpha#7"), hold]), page(change_row(7))))[1]
    assert [s.reason for s in steps.changes] == ["reader_due"]


def test_work_drive_state_from_rows_claim_after_the_lanes_last_end_counts() -> None:
    earlier = line("19:00:00", "TERMINAL", "read-one", "ticket=OMN-9", "outcome=done")
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "host=h1",
        "run=rlane-read-one-1",
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), earlier, claim]),
            page(change_row(7)),
            (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),),
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("claimed", False)]


def test_work_drive_next_step_hold_of_another_change_holds_only_that_one() -> None:
    hold = "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | pr=alpha#8 | wait"
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), end("alpha#8"), hold]),
            page(change_row(7), change_row(8)),
        )
    )[1]
    assert {s.number: s.reason for s in steps.changes} == {
        7: "reader_due",
        8: "held",
    }


def test_work_drive_next_step_release_naming_another_change_lifts_nothing() -> None:
    hold = "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | pr=alpha#7 | wait"
    other = "2026-12-30T20:50:00Z | RELEASE | lane=owner | re=h1 | pr=alpha#8 | go"
    steps = run(
        node(InMemoryLedger([end("alpha#7"), hold, other]), page(change_row(7)))
    )[1]
    assert [(s.reason, s.owner) for s in steps.changes] == [("held", "holder")]


@pytest.mark.parametrize("newest_first", [False, True])
def test_work_drive_state_from_rows_newest_page_row_is_read(
    newest_first: bool,
) -> None:
    older = change_row(7, head_sha="f" * 40, observed_at=NOW - timedelta(seconds=60))
    newer = change_row(7)
    rows = (newer, older) if newest_first else (older, newer)
    steps = run(node(InMemoryLedger([end("alpha#7")]), page(*rows)))[1]
    assert [(s.reason, s.head) for s in steps.changes] == [("reader_due", HEAD)]


def test_work_drive_state_from_rows_head_cell_in_capitals_is_the_head() -> None:
    row = line(
        "20:22:40",
        "TERMINAL",
        "build-one",
        "outcome=done",
        "pr=alpha#7",
        f"head={HEAD.upper()}",
    )
    steps = run(node(InMemoryLedger([row]), page(change_row(7))))[1]
    assert [(s.reason, s.writer) for s in steps.changes] == [
        ("reader_due", "build-one")
    ]


def test_work_drive_state_from_rows_claim_before_the_lanes_newest_end_is_over() -> None:
    """A second claim that is still open makes the pass read the hosts at all."""
    earlier = line("19:00:00", "TERMINAL", "read-one", "ticket=OMN-9")
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "host=h1",
        "run=rlane-read-one-1",
    )
    closing = line("20:40:00", "TERMINAL", "read-one", "ticket=OMN-1")
    other = line(
        "20:35:00",
        "CLAIM",
        "read-two",
        "ticket=OMN-2",
        "host=h1",
        "run=rlane-read-two-1",
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), earlier, claim, other, closing]),
            page(change_row(7)),
            (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),),
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("reader_due", True)]


@pytest.mark.parametrize("cells", ["lane=owner", "lane=owner | repo=beta"])
def test_work_drive_next_step_hold_with_no_id_or_of_another_repository_holds_nothing(
    cells: str,
) -> None:
    named = "pr=alpha#7" if cells == "lane=owner" else "id=h1"
    hold = f"2026-12-30T20:40:00Z | HOLD | {cells} | {named} | wait"
    steps = run(node(InMemoryLedger([end("alpha#7"), hold]), page(change_row(7))))[1]
    assert [s.reason for s in steps.changes] == ["reader_due"]


def test_work_drive_state_from_rows_page_row_of_another_repository_is_not_read() -> (
    None
):
    other = change_row(
        7,
        "example-org/beta",
        head_sha="f" * 40,
        observed_at=NOW + timedelta(seconds=1),
    )
    steps = run(node(InMemoryLedger([end("alpha#7")]), page(change_row(7), other)))[1]
    assert [(s.reason, s.head) for s in steps.changes] == [("reader_due", HEAD)]


def test_work_drive_state_from_rows_page_row_with_the_short_name_is_read() -> None:
    steps = run(node(InMemoryLedger([end("alpha#7")]), page(change_row(7, "alpha"))))[1]
    assert [s.reason for s in steps.changes] == ["reader_due"]


@pytest.mark.parametrize("head", ["", "a1b2c3"])
def test_work_drive_unread_is_named_page_row_with_no_usable_head(head: str) -> None:
    steps = run(
        node(InMemoryLedger([end("alpha#7")]), page(change_row(7, head_sha=head)))
    )[1]
    assert [(s.reason, s.head) for s in steps.changes] == [("change_unread", HEAD)]


def test_work_drive_state_from_rows_pr_cell_naming_two_changes_counts_for_both() -> (
    None
):
    steps = run(
        node(
            InMemoryLedger([end("alpha#7,alpha#8")]),
            page(change_row(7), change_row(8)),
        )
    )[1]
    assert [(s.number, s.reason) for s in steps.changes] == [
        (7, "reader_due"),
        (8, "reader_due"),
    ]


def test_work_drive_state_from_rows_pr_cell_with_an_owner_keeps_it() -> None:
    steps = run(
        node(
            InMemoryLedger([end("other-org/alpha#7")]),
            page(change_row(7, "other-org/alpha")),
        )
    )[1]
    assert [(s.repository, s.reason) for s in steps.changes] == [
        ("other-org/alpha", "reader_due")
    ]


def test_work_drive_state_from_rows_outcome_cell_of_the_writer_is_read() -> None:
    failed = line(
        "20:22:40",
        "TERMINAL",
        "build-one",
        "outcome=failed",
        "pr=alpha#7",
        f"head={HEAD}",
    )
    steps = run(node(InMemoryLedger([failed]), page(change_row(7))))[1]
    assert [(s.reason, s.owner) for s in steps.changes] == [
        ("writer_not_finished", "writer")
    ]
