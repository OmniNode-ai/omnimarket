# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cases of node_work_drive_scheduled_effect: the list of changes waiting for a next step, on the runtime tick."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from json import dumps
from pathlib import Path
from uuid import UUID

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import ValidationError

from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.lane_settlement import ModelHostRuns, ModelLaneHost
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
    ModelScheduleDeclaration,
    ModelScheduleRunEvent,
)
from omnimarket.models.work_drive.model_work_drive_compute import (
    ModelWorkDriveComputeRequest,
    ModelWorkDriveComputeResult,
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
from omnimarket.nodes.node_work_drive_compute.handlers.handler_work_drive_compute import (
    HandlerWorkDriveCompute,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.handlers import (
    handler_work_drive_scheduled,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.handlers import (
    handler_work_drive_scheduled as scheduled_handler,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.handlers.handler_work_drive_scheduled import (
    HandlerWorkDriveScheduled,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.models import (
    ModelWorkDriveScheduleOverlay,
    ModelWorkDriveSteps,
)
from tests.node_overlay_support import install_lab_host_table
from tests.nodes.node_work_drive_queue_effect.test_golden_chain_work_drive_queue import (
    place,
    queue,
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
        planned_authors=frozenset({"writer"}),
        ledger_read=ModelCommandLedgerReadRoute(
            route="command", command_env="UNUSED", timeout_seconds=1, row_limit=1
        ),
    )


def node(
    ledger: InMemoryLedger,
    seen: ModelPrStateProjectionPage | ModelPrStateProjectionRefusal,
    workers: tuple[ModelHostRuns, ...] = (ModelHostRuns(host="h1"),),
    declaration: ModelWorkDriveScheduleOverlay | None = None,
) -> HandlerWorkDriveScheduled:
    return HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            "node_work_drive_scheduled_effect",
            declaration=declaration or overlay_declaration(),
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
        ("refused", "writer", True)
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
    assert [(s.reason, s.owner) for s in steps.changes] == [("reader_due", "reader")]
    assert steps.changes[0].accepted_head is None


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
        "2026-12-30T20:00:00Z | CLAIM | lane=session-lane | ticket=OMN-28116 "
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


def watcher_file(
    folder: Path,
    tick_at: str = "2026-12-30T20:59:00Z",
    branch: dict[str, object] | None = None,
    **records: object,
) -> Path:
    path = folder / "state.json"
    settings = {"alpha": {"branches": {"dev": branch or {"contexts": ["lint"]}}}}
    path.write_text(
        json.dumps({"last_tick": tick_at, "prs": records, "settings": settings}),
        encoding="utf-8",
    )
    return path


def watched(
    number: int,
    *,
    red: bool = False,
    head: str = HEAD,
    failing: str = "lint",
    base: str = "dev",
    draft: bool = True,
    author: str | None = "writer",
) -> dict[str, dict[str, object]]:
    return {
        "facts": {
            **({} if author is None else {"author": author}),
            "state": "OPEN",
            "draft": draft,
            "base": base,
            "head_sha": head,
            "title": "feat(OMN-7): a draft",
        },
        "ci": {
            "sha": head,
            "verdict": "RED" if red else "GREEN",
            "red": [failing] if red else [],
        },
    }


def watcher_node(
    ledger: InMemoryLedger,
    path: Path,
    compute: HandlerWorkDriveCompute | None = None,
    **overlay_changes: object,
) -> HandlerWorkDriveScheduled:
    declaration = overlay_declaration().model_copy(
        update={
            "watcher_state_env": "WATCHER",
            "watcher_max_age_seconds": 480,
            **overlay_changes,
        }
    )
    return HandlerWorkDriveScheduled(
        gate=ScheduleGate("node_work_drive_scheduled_effect", declaration=declaration),
        row_source=lambda _route, _environ: ledger,
        environ={"WATCHER": str(path)},
        clock=lambda: NOW,
        read_workers=lambda _environ: (ModelHostRuns(host="h1"),),
        compute=compute or HandlerWorkDriveCompute(),
    )


class SeenCompute(HandlerWorkDriveCompute):
    """The real compute, keeping what it was asked."""

    def __init__(self) -> None:
        self.asked: list[ModelWorkDriveComputeRequest] = []

    def handle(
        self, request: ModelWorkDriveComputeRequest
    ) -> ModelWorkDriveComputeResult:
        self.asked.append(request)
        return super().handle(request)


def test_work_drive_next_step_watcher_state_is_the_list_of_open_changes(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path,
        **{"alpha#7": watched(7), "alpha#8": watched(8, red=True, draft=False)},
    )
    event, steps = run(
        watcher_node(InMemoryLedger([end("alpha#7")]), path, placing=True)
    )
    assert "state=watcher" in event.detail
    found = {s.number: s for s in steps.changes}
    assert (found[7].reason, found[7].due, found[7].ticket) == (
        "reader_due",
        True,
        "OMN-7",
    )
    assert (found[8].reason, found[8].owner, found[8].named_in_rows) == (
        "check_red",
        "writer",
        False,
    )
    assert found[8].red_contexts == ("lint",)
    assert steps.placing is True


def test_work_drive_next_step_placing_is_off_unless_the_record_says(
    tmp_path: Path,
) -> None:
    path = watcher_file(tmp_path, **{"alpha#7": watched(7)})
    _, steps = run(watcher_node(InMemoryLedger([end("alpha#7")]), path))
    assert steps.placing is False


@pytest.mark.parametrize("tick_at", ["2026-12-30T20:00:00Z", "not a time"])
def test_work_drive_unread_is_named_old_watcher_state_ends_the_pass(
    tmp_path: Path, tick_at: str
) -> None:
    path = watcher_file(tmp_path, tick_at, **{"alpha#7": watched(7)})
    result = watcher_node(InMemoryLedger([end("alpha#7")]), path).handle(tick())
    assert isinstance(result, ModelScheduleRunEvent)
    assert (result.outcome, result.detail.startswith("unread:")) == ("failed", True)


@pytest.mark.parametrize(
    "record",
    [
        watched(8, red=True, draft=False, failing="optional advice"),
        watched(8, red=True, draft=False, base="a-branch-the-file-never-read"),
        watched(8, red=True, draft=True),
    ],
)
def test_work_drive_next_step_only_a_required_red_check_wants_a_writer(
    tmp_path: Path, record: dict[str, object]
) -> None:
    path = watcher_file(tmp_path, **{"alpha#8": record})
    _event, steps = run(watcher_node(InMemoryLedger([]), path))
    assert steps is not None
    assert [step for step in steps.changes if step.owner == "writer" and step.due] == []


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


def test_work_drive_next_step_refusal_in_capitals_is_counted() -> None:
    refused = line(
        "20:30:00",
        "TERMINAL",
        "read-one",
        "outcome=done",
        "pr=alpha#7",
        f"head={HEAD}",
        "verdict=REFUSED",
    )
    steps = run(node(InMemoryLedger([end("alpha#7"), refused]), page(change_row(7))))[1]
    assert [(s.reason, s.owner, s.refusals) for s in steps.changes] == [
        ("refused", "writer", 1)
    ]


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


def writers_due(steps: ModelWorkDriveSteps) -> list[tuple[int, str]]:
    return [
        (s.number, s.reason) for s in steps.changes if s.owner == "writer" and s.due
    ]


def test_work_drive_next_step_ci_reading_of_another_head_wants_no_writer(
    tmp_path: Path,
) -> None:
    record = watched(8, red=True, draft=False)
    record["ci"] = {**record["ci"], "sha": "f" * 40}
    path = watcher_file(tmp_path, **{"alpha#8": record})
    compute = SeenCompute()
    _, steps = run(watcher_node(InMemoryLedger([]), path, compute))
    assert writers_due(steps) == []
    assert [asked.now.required_red for asked in compute.asked] == [None]


def test_work_drive_next_step_pass_limit_of_the_record_reaches_the_list(
    tmp_path: Path,
) -> None:
    path = watcher_file(tmp_path, **{"alpha#7": watched(7)})
    _, steps = run(
        watcher_node(InMemoryLedger([end("alpha#7")]), path, max_lines_per_pass=3)
    )
    assert steps.max_lines_per_pass == 3


@pytest.mark.parametrize(
    "branch",
    [
        {"unread": "no access", "contexts": ["lint"]},
        {"unread": "no access"},
    ],
)
def test_work_drive_unread_is_named_unread_branch_settings_are_not_required_checks(
    tmp_path: Path, branch: dict[str, object]
) -> None:
    path = watcher_file(
        tmp_path, branch=branch, **{"alpha#8": watched(8, red=True, draft=False)}
    )
    compute = SeenCompute()
    _, steps = run(watcher_node(InMemoryLedger([]), path, compute))
    assert writers_due(steps) == []
    assert [asked.now.required_red for asked in compute.asked] == [None]


def test_work_drive_next_step_red_check_of_a_rule_wants_a_writer(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path,
        branch={"rule_contexts": ["lint"]},
        **{"alpha#8": watched(8, red=True, draft=False)},
    )
    _, steps = run(watcher_node(InMemoryLedger([]), path))
    assert writers_due(steps) == [(8, "check_red")]


def test_work_drive_state_from_rows_watcher_change_of_another_repository_is_not_listed(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path,
        **{"alpha#7": watched(7), "gamma#3": watched(3), "alpha#x": watched(1)},
    )
    compute = SeenCompute()
    run(watcher_node(InMemoryLedger([]), path, compute))
    assert [(asked.repository, asked.number) for asked in compute.asked] == [
        ("example-org/alpha", 7)
    ]


@pytest.mark.parametrize("state", ["MERGED", "CLOSED", "unheard_of"])
def test_work_drive_state_from_rows_only_open_changes_are_added(
    tmp_path: Path, state: str
) -> None:
    record = watched(8)
    record["facts"] = {**record["facts"], "state": state}
    path = watcher_file(tmp_path, **{"alpha#7": watched(7), "alpha#8": record})
    compute = SeenCompute()
    run(watcher_node(InMemoryLedger([]), path, compute))
    assert [asked.number for asked in compute.asked] == [7]


@pytest.mark.parametrize(
    ("draft", "read_as"),
    [
        (True, True),
        (False, False),
        ("false", False),
        (" False ", False),
        ("TRUE", True),
        ("no", None),
        (None, None),
    ],
)
def test_work_drive_state_from_rows_draft_flag_as_a_string(
    tmp_path: Path, draft: object, read_as: bool | None
) -> None:
    record = watched(8, red=True)
    record["facts"] = {**record["facts"], "draft": draft}
    path = watcher_file(tmp_path, **{"alpha#8": record})
    compute = SeenCompute()
    _, steps = run(watcher_node(InMemoryLedger([]), path, compute))
    assert [asked.now.draft for asked in compute.asked] == [read_as]
    assert writers_due(steps) == ([(8, "check_red")] if read_as is False else [])


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"state": "unheard_of"}, "change_unread"),
        ({"head_sha": ""}, "change_unread"),
        ({"state": "open"}, "reader_due"),
    ],
)
def test_work_drive_unread_is_named_watcher_facts_that_cannot_be_used(
    tmp_path: Path, changes: dict[str, str], reason: str
) -> None:
    record = watched(7)
    record["facts"] = {**record["facts"], **changes}
    path = watcher_file(tmp_path, **{"alpha#7": record})
    _, steps = run(watcher_node(InMemoryLedger([end("alpha#7")]), path))
    assert [s.reason for s in steps.changes] == [reason]


def test_work_drive_next_step_page_row_with_a_red_required_check_wants_a_writer() -> (
    None
):
    red = change_row(
        7,
        draft=False,
        required_verdict="RED",
        red_contexts=["lint"],
        title="feat(OMN-7): a change",
    )
    steps = run(node(InMemoryLedger([end("alpha#7")]), page(red)))[1]
    assert [(s.reason, s.due, s.red_contexts, s.ticket) for s in steps.changes] == [
        ("check_red", True, ("lint",), "OMN-7")
    ]


@pytest.mark.parametrize(("verdict", "read_as"), [("NONE", None), ("GREEN", False)])
def test_work_drive_next_step_page_row_with_no_red_required_check_lists_none(
    verdict: str, read_as: bool | None
) -> None:
    seen = change_row(
        7, draft=False, required_verdict=verdict, red_contexts=["optional advice"]
    )
    compute = SeenCompute()
    handler = node(InMemoryLedger([end("alpha#7")]), page(seen))
    handler._compute = compute
    steps = run(handler)[1]
    assert [asked.now.required_red for asked in compute.asked] == [read_as]
    assert [s.red_contexts for s in steps.changes] == [()]


def test_work_drive_next_step_only_an_end_row_counts_as_a_refusal() -> None:
    claim = line("20:30:00", "CLAIM", "read-one", "pr=alpha#7", "verdict=refused")
    steps = run(node(InMemoryLedger([end("alpha#7"), claim]), page(change_row(7))))[1]
    assert [s.refusals for s in steps.changes] == [0]


class RecordingBus:
    """A bus that keeps what was published, opened as the hand pass opens one."""

    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []

    async def __aenter__(self) -> RecordingBus:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def publish(self, topic: str, _key: bytes | None, value: bytes) -> None:
        self.published.append((topic, value))


class Recorded:
    """A queue node that keeps what it was handed."""

    def __init__(self) -> None:
        self.handed: list[ModelWorkDriveSteps] = []

    def handle(self, steps: ModelWorkDriveSteps) -> ModelScheduleRunEvent:
        self.handed.append(steps)
        return ScheduleGate(
            "node_work_drive_scheduled_effect", declaration=overlay_declaration()
        ).run_event(
            tick_id="t",
            scheduled_for=NOW,
            fired_at=NOW,
            outcome="completed",
            detail="placed",
        )


@pytest.mark.parametrize(
    ("argv", "handed", "listed"),
    [
        ([], 0, ["alpha#7", "alpha#8"]),
        (["--due-only"], 0, ["alpha#7"]),
        (["--place", "--bus-lane", "dev"], 1, ["alpha#7", "alpha#8"]),
    ],
)
def test_work_drive_places_once_a_hand_pass_places_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    handed: int,
    listed: list[str],
) -> None:
    hold = "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | pr=alpha#8 | wait"
    made = run(
        node(
            InMemoryLedger([end("alpha#7"), end("alpha#8"), hold]),
            page(change_row(7), change_row(8)),
        )
    )
    queue_node = Recorded()
    monkeypatch.setattr(HandlerWorkDriveScheduled, "handle", lambda *_args: made)
    monkeypatch.setattr(handler_work_drive_scheduled, "QUEUE_NODE", lambda: queue_node)
    monkeypatch.setattr(
        handler_work_drive_scheduled, "OPEN_BUS", lambda _lane: RecordingBus()
    )
    assert handler_work_drive_scheduled._run_by_hand(argv) == 0
    printed = capsys.readouterr().out.splitlines()
    assert [text.split()[0] for text in printed if text.startswith("alpha#")] == listed
    assert len(queue_node.handed) == handed


def test_work_drive_unread_is_named_hand_pass_fails_without_a_list(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = FailingPage([end("alpha#7")], "TERMINAL")
    event = node(ledger, page(change_row(7))).handle(tick())
    assert isinstance(event, ModelScheduleRunEvent)
    monkeypatch.setattr(HandlerWorkDriveScheduled, "handle", lambda *_args: event)

    assert handler_work_drive_scheduled._run_by_hand([]) == 1
    assert capsys.readouterr().out == f"no list: {event.detail}\n"


def test_work_drive_places_once_oldest_due_change_gets_the_only_slot(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path,
        tick_at=NOW.isoformat(),
        branch=None,
        **{"alpha#7": watched(7), "beta#8": watched(8)},
    )
    ledger = InMemoryLedger([end("alpha#7"), end("beta#8", stamp="20:00:00")])
    _, steps = run(
        watcher_node(ledger, path, placing=True, max_lines_per_pass=1, max_jobs_alive=2)
    )
    # Give the queue the newer change first, regardless of the scheduler's order.
    by_name = tuple(sorted(steps.changes, key=lambda step: step.repository))
    result = place(queue(), steps.model_copy(update={"changes": by_name}))

    assert [(line.repository, line.number) for line in result.sent] == [
        ("example-org/beta", 8)
    ]
    assert result.skipped == {"pass_limit": 1}


def test_work_drive_places_once_unrelated_waiting_lane_leaves_a_slot(
    tmp_path: Path,
) -> None:
    held = queue()
    held.enqueue_documents(
        {"other": "other\tOMN-9\talpha\tlab\talpha#9\tbrief\tsonnet"}
    )
    path = watcher_file(
        tmp_path, tick_at=NOW.isoformat(), branch=None, **{"alpha#7": watched(7)}
    )
    _, steps = run(
        watcher_node(
            InMemoryLedger([end("alpha#7")]),
            path,
            placing=True,
            max_lines_per_pass=1,
            max_jobs_alive=1,
        )
    )
    result = place(held, steps)
    assert result.skipped == {}
    assert [line.number for line in result.sent] == [7]
    assert set(held.pending()) == {"other"}


def test_work_drive_places_once_a_hand_pass_publishes_each_delegation_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    made = run(node(InMemoryLedger([end("alpha#7")]), page(change_row(7))))
    request = ModelDelegateSkillRequest(
        prompt="job", task_type="code_review", source="claude-code", wait=False
    )

    class Sends:
        def handle(self, steps: ModelWorkDriveSteps) -> tuple[object, ...]:
            return (request, steps)

    bus = RecordingBus()
    monkeypatch.setattr(HandlerWorkDriveScheduled, "handle", lambda *_args: made)
    monkeypatch.setattr(handler_work_drive_scheduled, "QUEUE_NODE", Sends)
    monkeypatch.setattr(handler_work_drive_scheduled, "OPEN_BUS", lambda _lane: bus)
    argv = ["--place", "--bus-lane", "dev"]
    assert handler_work_drive_scheduled._run_by_hand(argv) == 0
    ((topic, value),) = bus.published
    assert topic == "onex.cmd.omnimarket.delegate-skill.v1"
    assert json.loads(value)["payload"]["task_type"] == "code_review"


def test_work_drive_places_once_a_hand_pass_with_no_bus_lane_places_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never() -> None:
        raise AssertionError("the queue node was built with no bus to publish on")

    monkeypatch.setattr(handler_work_drive_scheduled, "QUEUE_NODE", never)
    assert handler_work_drive_scheduled._run_by_hand(["--place"]) == 1
    assert "--bus-lane" in capsys.readouterr().out


def claim(stamp: str, lane: str, *cells: str) -> str:
    running = ("host=h1", "run=rlane-read-one-1")
    return line(stamp, "CLAIM", lane, *(cells or ("ticket=OMN-1",)), *running)


def reasons(*lines: str) -> list[tuple[int, str]]:
    workers = (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),)
    steps = run(node(InMemoryLedger(lines), page(change_row(7)), workers))[1]
    return [(s.number, s.reason) for s in steps.changes]


@pytest.mark.parametrize(
    "claimed",
    [
        claim("20:30:00", "read-one"),
        claim("20:30:00", "read-one", "pr=alpha#7"),
    ],
)
def test_work_drive_state_from_rows_open_claim_counts(claimed: str) -> None:
    assert reasons(end("alpha#7"), claimed) == [(7, "claimed")]


@pytest.mark.parametrize("closed_at", ["20:30:00", "20:40:00"])
def test_work_drive_state_from_rows_claim_up_to_its_lanes_newest_end_is_over(
    closed_at: str,
) -> None:
    earlier = line("19:00:00", "TERMINAL", "read-one", "ticket=OMN-9")
    closing = line(closed_at, "TERMINAL", "read-one", "ticket=OMN-1")
    for ends in ((earlier, closing), (closing, earlier)):
        assert reasons(end("alpha#7"), claim("20:30:00", "read-one"), *ends) == [
            (7, "reader_due")
        ]


def test_work_drive_state_from_rows_end_of_another_lane_closes_no_claim() -> None:
    other = line("20:40:00", "TERMINAL", "read-two", "ticket=OMN-9")
    assert reasons(end("alpha#7"), claim("20:30:00", "read-one"), other) == [
        (7, "claimed")
    ]


def test_work_drive_state_from_rows_claim_naming_another_change_stays_there() -> None:
    """A claim with a pr cell is not also spread over every change of its ticket."""
    other = claim("20:30:00", "read-one", "ticket=OMN-1", "pr=alpha#8")
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), other]),
            page(change_row(7), change_row(8)),
        )
    )[1]
    assert {s.number: s.reason for s in steps.changes} == {
        7: "reader_due",
        # Its own claim names a run no host holds and it left no verdict.
        8: "reader_due",
    }


def test_work_drive_state_from_rows_only_a_claim_spreads_over_its_ticket() -> None:
    """A later end row of the ticket that names no change is no reading of it."""
    loose = line(
        "20:30:00",
        "TERMINAL",
        "read-one",
        "ticket=OMN-1",
        f"head={HEAD}",
        "verdict=refused",
    )
    assert reasons(end("alpha#7"), loose) == [(7, "reader_due")]


def test_work_drive_next_step_list_is_sorted_by_since_repository_and_number() -> None:
    lines = [
        end("beta#1", "20:00:00"),
        end("alpha#9", "20:00:00"),
        end("alpha#2", "20:00:00"),
        end("alpha#1", "20:10:00"),
    ]
    rows = (
        change_row(1, "example-org/beta"),
        change_row(9),
        change_row(2),
        change_row(1),
    )
    steps = run(node(InMemoryLedger(lines), page(*rows)))[1]
    assert [(s.repository[-5:], s.number) for s in steps.changes] == [
        ("alpha", 2),
        ("alpha", 9),
        ("/beta", 1),
        ("alpha", 1),
    ]


def test_work_drive_next_step_list_takes_the_live_head_or_the_end_rows() -> None:
    unread = run(
        node(InMemoryLedger([end("alpha#7")]), page(change_row(7, head_sha="")))
    )[1]
    assert [s.head for s in unread.changes] == [HEAD]
    working = line("20:30:00", "CLAIM", "build-two", "pr=alpha#7")
    moved = run(
        node(
            InMemoryLedger([end("alpha#7"), working]),
            page(change_row(7, head_sha="f" * 40)),
        )
    )[1]
    assert [(s.reason, s.head) for s in moved.changes] == [("head_moved", "f" * 40)]


def test_work_drive_unread_is_named_detail_says_what_was_read() -> None:
    event, _ = run(
        node(
            InMemoryLedger([end("alpha#7")]),
            ModelPrStateProjectionRefusal(status_code=500, error="page_refused"),
        )
    )
    assert "state=page_refused holds=read" in event.detail
    event, _ = run(node(FailingPage([end("alpha#7")], "HOLD"), page(change_row(7))))
    assert "state=read holds=unread" in event.detail


def test_work_drive_unread_is_named_no_record_of_settings_does_nothing() -> None:
    assert HandlerWorkDriveScheduled(environ={}).handle(tick()) is None


def test_work_drive_unread_is_named_record_of_another_kind_does_nothing() -> None:
    plain = ModelScheduleDeclaration(
        job_id="work_drive", run_interval_seconds=900, grace_seconds=0
    )
    handler = HandlerWorkDriveScheduled(
        gate=ScheduleGate("node_work_drive_scheduled_effect", declaration=plain)
    )
    assert handler.handle(tick()) is None


def test_work_drive_state_from_rows_end_with_no_lane_closes_no_claim() -> None:
    loose_claim = (
        "2026-12-30T20:30:00Z | CLAIM | ticket=OMN-1 | host=h1 | "
        "run=rlane-read-one-1 | a sentence"
    )
    loose_end = "2026-12-30T20:40:00Z | TERMINAL | ticket=OMN-1 | a sentence"
    assert reasons(end("alpha#7"), loose_claim, loose_end) == [(7, "claimed")]


def test_work_drive_next_step_release_naming_the_held_change_lifts_it() -> None:
    hold = "2026-12-30T20:40:00Z | HOLD | lane=owner | id=h1 | repo=alpha | wait"
    lift = "2026-12-30T20:50:00Z | RELEASE | lane=owner | re=h1 | pr=alpha#7 | go"
    assert reasons(end("alpha#7"), hold, lift) == [(7, "reader_due")]


def test_work_drive_unread_is_named_page_head_of_seven_characters_is_read() -> None:
    steps = run(
        node(InMemoryLedger([end("alpha#7")]), page(change_row(7, head_sha=HEAD[:7])))
    )[1]
    assert [(s.reason, s.head) for s in steps.changes] == [("reader_due", HEAD[:7])]


def test_work_drive_next_step_list_puts_a_change_with_no_writer_first() -> None:
    reading = line(
        "20:00:00",
        "TERMINAL",
        "read-one",
        "pr=alpha#8",
        f"head={HEAD}",
        "verdict=accepted",
    )
    steps = run(
        node(
            InMemoryLedger([end("alpha#7"), reading]),
            page(change_row(7), change_row(8)),
        )
    )[1]
    assert [(s.number, s.since is None) for s in steps.changes] == [
        (8, True),
        (7, False),
    ]


def test_work_drive_unread_is_named_the_given_latch_hears_the_refusal() -> None:
    heard: list[Exception] = []

    class Latch(ScheduledOverlayRefusalLatch):
        def refuse(self, exc: Exception) -> None:
            heard.append(exc)

    handler = HandlerWorkDriveScheduled(
        environ={}, refusals=Latch("node_work_drive_scheduled_effect")
    )
    assert handler.handle(tick()) is None
    assert len(heard) == 1


def test_work_drive_next_step_only_our_own_accounts_changes_are_planned(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path,
        **{
            "alpha#7": watched(7),
            "alpha#8": watched(8, author="a-colleague"),
            "alpha#9": watched(9, author=None),
        },
    )
    lines = [end("alpha#7"), end("alpha#8"), end("alpha#9")]
    steps = run(
        watcher_node(InMemoryLedger(lines), path, planned_authors=frozenset({"writer"}))
    )[1]
    assert {s.number: (s.reason, s.owner, s.due) for s in steps.changes} == {
        7: ("reader_due", "reader", True),
        8: ("author_not_ours", "nobody", False),
        9: ("author_unread", "observer", False),
    }
    assert steps.counts == {
        "author_not_ours": 1,
        "author_unread": 1,
        "reader_due": 1,
    }


def test_work_drive_next_step_a_record_that_names_no_author_plans_nothing(
    tmp_path: Path,
) -> None:
    path = watcher_file(tmp_path, **{"alpha#7": watched(7)})
    steps = run(
        watcher_node(
            InMemoryLedger([end("alpha#7")]), path, planned_authors=frozenset()
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("author_not_ours", False)]


def test_work_drive_next_step_left_out_repository_and_change_are_named(
    tmp_path: Path,
) -> None:
    path = watcher_file(tmp_path, **{"alpha#7": watched(7), "beta#3": watched(3)})
    steps = run(
        watcher_node(
            InMemoryLedger([end("alpha#7"), end("beta#3")]),
            path,
            left_out_repositories=frozenset({"beta"}),
            left_out_changes=frozenset({"alpha#7"}),
        )
    )[1]
    assert {s.number: (s.reason, s.due) for s in steps.changes} == {
        3: ("repository_left_out", False),
        7: ("left_out_by_decision", False),
    }


@pytest.mark.parametrize(
    ("accepted", "expected", "named"),
    [
        (HEAD[:8], ("accepted_by_record", "nobody", False), HEAD[:8]),
        ("ffffffff", ("reader_due", "reader", True), "ffffffff"),
    ],
)
def test_work_drive_next_step_accepted_head_of_the_record_counts_as_decided(
    tmp_path: Path, accepted: str, expected: tuple[str, str, bool], named: str
) -> None:
    path = watcher_file(tmp_path, **{"alpha#7": watched(7)})
    steps = run(
        watcher_node(
            InMemoryLedger([end("alpha#7")]),
            path,
            accepted_heads=(f"alpha#7@{accepted}",),
        )
    )[1]
    (step,) = steps.changes
    assert (step.reason, step.owner, step.due) == expected
    # A head that moved past the accepted one is listed with both.
    assert (step.head, step.accepted_head) == (HEAD, named)


def test_work_drive_next_step_full_repository_name_matches_the_change(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path, tick_at=NOW.isoformat(), branch=None, **{"alpha#7": watched(7)}
    )
    _, steps = run(
        watcher_node(
            InMemoryLedger([end("alpha#7")]),
            path,
            left_out_changes=frozenset({"example-org/alpha#7"}),
        )
    )
    (step,) = steps.changes
    assert (step.reason, step.owner, step.due) == (
        "left_out_by_decision",
        "nobody",
        False,
    )


def test_work_drive_state_from_rows_acceptance_is_scoped_to_one_change(
    tmp_path: Path,
) -> None:
    path = watcher_file(
        tmp_path,
        tick_at=NOW.isoformat(),
        branch=None,
        **{"alpha#7": watched(7), "alpha#8": watched(8)},
    )
    _, steps = run(
        watcher_node(
            InMemoryLedger([end("alpha#7"), end("alpha#8")]),
            path,
            accepted_heads=(f"alpha#7@{HEAD}",),
        )
    )
    assert {s.number: (s.accepted_head, s.reason, s.due) for s in steps.changes} == {
        7: (HEAD, "accepted_by_record", False),
        8: (None, "reader_due", True),
    }


def test_work_drive_state_from_rows_pr_cell_with_a_space_names_both_changes() -> None:
    seen = page(change_row(7), change_row(3, "example-org/beta"))
    steps = run(node(InMemoryLedger([end("alpha#7, beta#3")]), seen))[1]
    assert sorted((s.repository, s.number, s.reason) for s in steps.changes) == [
        ("example-org/alpha", 7, "reader_due"),
        ("example-org/beta", 3, "reader_due"),
    ]


def test_work_drive_unread_is_named_ledger_route_not_bound() -> None:
    handler = HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            "node_work_drive_scheduled_effect", declaration=overlay_declaration()
        ),
        environ={},
        clock=lambda: NOW,
    )
    result = handler.handle(tick())
    assert isinstance(result, ModelScheduleRunEvent)
    assert (result.outcome, result.detail) == (
        "failed",
        "unread: the ledger route is not bound",
    )


def test_work_drive_next_step_id_is_of_the_first_generation() -> None:
    steps = run(node(InMemoryLedger([end("alpha#7")]), page(change_row(7))))[1]
    facts = ["example-org/alpha", 7, HEAD, "reader", 0]
    expected = sha256(dumps(facts, separators=(",", ":")).encode()).hexdigest()
    assert steps.changes[0].obligation_id == expected


def test_work_drive_next_step_jobs_alive_are_counted_from_open_claim_rows() -> None:
    lines = [
        claim("20:30:00", "reading2-alpha-1-abc-v", "ticket=OMN-2"),
        claim("20:31:00", "writer2-alpha-2-abc", "ticket=OMN-2"),
        end("alpha#7", stamp="20:40:00", lane="writer2-alpha-2-abc"),
        claim("20:32:00", "build-two", "ticket=OMN-2"),
    ]
    workers = (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),)
    steps = run(node(InMemoryLedger(lines), page(change_row(7)), workers))[1]
    assert steps.live_job_lanes == ("reading2-alpha-1-abc-v",)
    assert steps.max_jobs_alive == 0


def test_work_drive_state_from_rows_jobs_alive_skip_a_dead_run_and_keep_an_unread_host() -> (
    None
):
    lines = [
        line(
            "20:30:00",
            "CLAIM",
            "reading2-dead",
            "ticket=OMN-2",
            "host=h1",
            "run=rlane-dead",
        ),
        line(
            "20:30:00",
            "CLAIM",
            "reading2-live",
            "ticket=OMN-2",
            "host=h1",
            "run=rlane-live",
        ),
        line(
            "20:30:00",
            "CLAIM",
            "writer2-unread",
            "ticket=OMN-2",
            "host=h2",
            "run=rlane-unread",
        ),
    ]
    workers = (
        ModelHostRuns(host="h1", live=("rlane-live",)),
        ModelHostRuns(host="h2", unread="exit 255"),
    )
    steps = run(node(InMemoryLedger(lines), page(change_row(7)), workers))[1]
    assert steps.live_job_lanes == ("reading2-live", "writer2-unread")


def test_work_drive_state_from_rows_claim_with_a_pr_cell_stays_off_the_tickets_other_change() -> (
    None
):
    lines = [
        end("alpha#7"),
        end("alpha#8"),
        line(
            "20:30:00",
            "CLAIM",
            "reading2-eight",
            "ticket=OMN-1",
            "pr=alpha#8",
            "host=h1",
            "run=rlane-eight",
        ),
    ]
    workers = (ModelHostRuns(host="h1", live=("rlane-eight",)),)
    steps = run(
        node(InMemoryLedger(lines), page(change_row(7), change_row(8)), workers)
    )[1]
    assert {s.number: (s.reason, s.due) for s in steps.changes} == {
        7: ("reader_due", True),
        8: ("claimed", False),
    }


def test_work_drive_next_step_scheduled_pass_reads_the_lab_hosts_but_the_local_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = install_lab_host_table(
        monkeypatch,
        tmp_path,
        [
            {"name": "h1", "target": "192.0.2.1", "fallback_targets": ["192.0.2.2"]},
            {"name": "here", "target": "192.0.2.3", "local": True},
            {
                "name": "off",
                "target": "192.0.2.4",
                "available": False,
                "unavailable_reason": "out of service",
            },
        ],
    )
    asked: list[ModelLaneHost] = []

    def answer_of(row: ModelLaneHost, *_: object) -> ModelHostRuns:
        asked.append(row)
        return ModelHostRuns(host=row.name, live=("rlane-live",))

    monkeypatch.setattr(scheduled_handler, "read_host", answer_of)
    claim = line(
        "20:30:00",
        "CLAIM",
        "reading2-live",
        "ticket=OMN-1",
        "host=h1",
        "run=rlane-live",
    )
    handler = HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            "node_work_drive_scheduled_effect", declaration=overlay_declaration()
        ),
        row_source=lambda _route, _environ: InMemoryLedger([end("alpha#7"), claim]),
        page_source=lambda _client: Source(page(change_row(7))),
        open_client=lambda _url: Client(),
        address={"projection_api_url": "projection.invalid"},
        environ={"ONEX_LAB_RUN_HOSTS": str(table)},
        clock=lambda: NOW,
    )
    steps = run(handler)[1]
    assert [(row.name, row.targets) for row in asked] == [
        ("h1", ("192.0.2.1", "192.0.2.2"))
    ]
    assert [(s.reason, s.due) for s in steps.changes] == [("claimed", False)]
    assert steps.live_job_lanes == ("reading2-live",)


def test_work_drive_unread_is_named_record_with_a_watcher_needs_its_age() -> None:
    record = overlay_declaration().model_dump()
    record["watcher_state_env"] = "WATCHER"
    with pytest.raises(ValidationError, match="needs watcher_max_age_seconds"):
        ModelWorkDriveScheduleOverlay.model_validate(record)
    record["watcher_max_age_seconds"] = 480
    assert ModelWorkDriveScheduleOverlay.model_validate(record).watcher_state_env


def test_work_drive_unread_is_named_claim_naming_the_change_on_an_unread_host() -> None:
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "pr=alpha#7",
        "host=h1",
        "run=rlane-read-one-1",
    )
    ledger = InMemoryLedger([end("alpha#7"), claim])
    workers = (ModelHostRuns(host="h1", unread="exit 255"),)
    steps = run(node(ledger, page(change_row(7)), workers))[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("change_unread", False)]


def test_work_drive_unread_is_named_unreadable_host_table_still_lists_the_change(
    tmp_path: Path,
) -> None:
    claim = line(
        "20:30:00",
        "CLAIM",
        "read-one",
        "ticket=OMN-1",
        "pr=alpha#7",
        "host=h1",
        "run=rlane-read-one-1",
    )
    handler = HandlerWorkDriveScheduled(
        gate=ScheduleGate(
            "node_work_drive_scheduled_effect", declaration=overlay_declaration()
        ),
        row_source=lambda _route, _environ: InMemoryLedger([end("alpha#7"), claim]),
        page_source=lambda _client: Source(page(change_row(7))),
        open_client=lambda _url: Client(),
        address={"projection_api_url": "projection.invalid"},
        environ={"ONEX_LAB_RUN_HOSTS": str(tmp_path / "no_such_table.yaml")},
        clock=lambda: NOW,
    )
    steps = run(handler)[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("change_unread", False)]


def test_work_drive_places_once_the_record_s_last_try_backend_reaches_the_steps() -> (
    None
):
    named = overlay_declaration().model_copy(
        update={"last_try_backend_id": "example-pin-only-backend"}
    )
    handler = node(
        InMemoryLedger([end("alpha#7")]), page(change_row(7)), declaration=named
    )
    _, steps = run(handler)
    assert steps.last_try_backend_id == "example-pin-only-backend"


def test_work_drive_next_step_blocked_writer_is_on_the_blocked_list() -> None:
    ended = line(
        "20:22:40",
        "TERMINAL",
        "build-one",
        "ticket=OMN-1",
        "outcome=blocked",
        "blocker=a required check could not run",
        "pr=alpha#7",
        f"head={HEAD}",
    )
    _, steps = run(node(InMemoryLedger([ended]), page(change_row(7))))
    assert steps.changes == ()
    (blocked,) = steps.blocked
    assert (blocked.number, blocked.reason, blocked.owner, blocked.due) == (
        7,
        "writer_blocked",
        "writer",
        False,
    )
    assert blocked.blocker == "a required check could not run"
    assert steps.counts == {"writer_blocked": 1}


def _two_changes(*lines: str) -> dict[int, str]:
    workers = (ModelHostRuns(host="h1", live=("rlane-read-one-1",)),)
    seen = page(change_row(7), change_row(8))
    ledger = InMemoryLedger([end("alpha#7"), end("alpha#8"), *lines])
    steps = run(node(ledger, seen, workers))[1]
    return {s.number: s.reason for s in steps.changes}


def test_work_drive_state_from_rows_claim_with_no_pr_holds_the_lanes_last_change() -> (
    None
):
    first = line("20:23:00", "TERMINAL", "read-one", "ticket=OMN-9", "pr=alpha#7")
    last = line("20:24:00", "TERMINAL", "read-one", "ticket=OMN-9", "pr=alpha#8")
    assert _two_changes(first, last, claim("20:30:00", "read-one")) == {
        7: "reader_due",
        8: "claimed",
    }


def test_work_drive_state_from_rows_claim_of_a_lane_that_named_none_holds_no_change_of_several() -> (
    None
):
    assert _two_changes(claim("20:30:00", "read-one")) == {
        7: "reader_due",
        8: "reader_due",
    }


HAND_READING = json.loads(
    (Path(__file__).parent / "fixtures" / "hand_reading_30.json").read_text(
        encoding="utf-8"
    )
)


def test_work_drive_next_step_recorded_hand_reading_of_30_changes() -> None:
    """30 changes read by hand before a pass: each answer is recorded, and each difference from the hand has its cause."""
    at = datetime.fromisoformat(HAND_READING["made_at"])
    cases = HAND_READING["cases"]
    seen = page(
        *(
            change_row(
                case["number"],
                head_sha=case["head"],
                draft=case["draft"],
                author="writer" if case["planned_author"] else "outsider",
                observed_at=at,
            )
            for case in cases
        )
    )
    handler = node(
        InMemoryLedger(HAND_READING["rows"]),
        seen,
        tuple(
            ModelHostRuns(host=host, live=tuple(HAND_READING["live_runs"]))
            for host in HAND_READING["hosts"]
        ),
        overlay_declaration().model_copy(
            update={
                "window_seconds": HAND_READING["window_seconds"],
                "ended_with_draft": frozenset({"done", "partial", "handed-off"}),
            }
        ),
    )
    _, steps = run(handler, at)
    reasons = {s.number: s.reason for s in (*steps.changes, *steps.blocked)}

    assert len(cases) == 30
    assert {c["case"]: reasons.get(c["number"], "not_listed") for c in cases} == {
        c["case"]: c["expected"] for c in cases
    }
    for case in cases:
        agrees = case["expected"] == case["hand"] or (
            case["hand"] == "nobody"
            and case["expected"] in ("read", "closed", "author_not_ours")
        )
        assert agrees != bool(case["why_hand_differs"]), case["case"]


NEW_HEAD = "f" * 40


def listed(
    lines: Sequence[str], seen: ModelPrStateRow | None = None, **declared: object
) -> list[tuple[int, str, str, bool]]:
    steps = run(
        node(
            InMemoryLedger(lines),
            page(seen or change_row(7)),
            declaration=overlay_declaration().model_copy(update=declared),
        )
    )[1]
    return [(s.number, s.reason, s.owner, s.due) for s in steps.changes]


def test_work_drive_next_step_dead_claim_with_no_verdict_wants_a_reader() -> None:
    claimed = line("20:00:00", "CLAIM", "read-one", "pr=alpha#7", "host=h1", "run=r1")
    closing = line("20:10:00", "TERMINAL", "read-one", "outcome=failed")
    assert listed([claimed, closing]) == [(7, "reader_due", "reader", True)]
    assert listed([claimed]) == [(7, "reader_due", "reader", True)]


def test_work_drive_next_step_new_head_with_no_live_lane_wants_a_reader() -> None:
    moved = change_row(7, head_sha=NEW_HEAD)
    assert listed([end("alpha#7")], moved) == [(7, "reader_due", "reader", True)]
    working = line("20:30:00", "CLAIM", "build-two", "pr=alpha#7")
    assert listed([end("alpha#7"), working], moved) == [
        (7, "head_moved", "reader", False)
    ]


def several(prs: str, heads: str) -> str:
    return line("20:22:40", "TERMINAL", "build-one", "outcome=done", f"pr={prs}", heads)


def test_work_drive_state_from_rows_several_heads_take_the_one_in_place() -> None:
    cell = several("alpha#8,alpha#7", f"head={'b' * 40},{HEAD}")
    seen = page(change_row(7), change_row(8, head_sha="b" * 40))
    steps = run(node(InMemoryLedger([cell]), seen))[1]
    assert {s.number: (s.head, s.reason) for s in steps.changes} == {
        7: (HEAD, "reader_due"),
        8: ("b" * 40, "reader_due"),
    }
    # Each head names its writer only where it is the live head of its own change.
    assert {s.number: s.writer for s in steps.changes} == {
        7: "build-one",
        8: "build-one",
    }


def test_work_drive_unread_is_named_heads_that_cannot_be_told() -> None:
    cell = several("alpha#7", f"head={'b' * 40},{HEAD}")
    steps = run(node(InMemoryLedger([cell]), page(change_row(7))))[1]
    assert [(s.reason, s.owner, s.due) for s in steps.changes] == [
        ("head_unread", "orchestrator", False)
    ]
    assert [e.reason for e in place(queue(), steps).exceptions] == ["head_unread"]
    later = end("alpha#7", stamp="20:30:00")
    assert listed([cell, later]) == [(7, "reader_due", "reader", True)]


def reading(stamp: str, lane: str, *cells: str) -> str:
    return line(
        stamp,
        "TERMINAL",
        lane,
        "outcome=done",
        "pr=alpha#7",
        f"head={HEAD}",
        *cells,
    )


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        ((), ("reader_due", "reader", True)),
        (("needs=reader",), ("reader_due", "reader", True)),
        (("needs=writer",), ("refused", "writer", True)),
        (("needs=ruling",), ("row_names_step", "orchestrator", False)),
    ],
)
def test_work_drive_next_step_lifted_refusal_takes_the_step_its_row_names(
    cells: tuple[str, ...], expected: tuple[str, str, bool]
) -> None:
    refused = reading("20:30:00", "read-one", "verdict=refused")
    lifted = reading("20:40:00", "body-one", *cells)
    assert listed([end("alpha#7"), refused, lifted]) == [(7, *expected)]


def test_work_drive_next_step_a_row_of_the_refusing_lane_lifts_nothing() -> None:
    refused = reading("20:30:00", "read-one", "verdict=refused")
    again = reading("20:40:00", "read-one")
    assert listed([end("alpha#7"), refused, again]) == [(7, "refused", "writer", True)]


def test_work_drive_next_step_a_failed_row_lifts_no_refusal() -> None:
    refused = reading("20:30:00", "read-one", "verdict=refused")
    failed = line(
        "20:40:00",
        "TERMINAL",
        "body-one",
        "outcome=failed",
        "pr=alpha#7",
        f"head={HEAD}",
    )
    assert listed([end("alpha#7"), refused, failed]) == [(7, "refused", "writer", True)]


def test_work_drive_next_step_a_step_no_rule_takes_is_raised() -> None:
    refused = reading("20:30:00", "read-one", "verdict=refused")
    lifted = reading("20:40:00", "body-one", "needs=ruling")
    ledger = InMemoryLedger([end("alpha#7"), refused, lifted])
    steps = run(node(ledger, page(change_row(7))))[1]
    assert [e.reason for e in place(queue(), steps).exceptions] == ["row_names_step"]


def test_work_drive_state_from_rows_reader_of_a_dead_claim_waits_since_its_end() -> (
    None
):
    claimed = line("20:00:00", "CLAIM", "read-one", "pr=alpha#7", "host=h1", "run=r1")
    closing = line("20:10:00", "TERMINAL", "read-one", "pr=alpha#7", "outcome=failed")
    steps = run(node(InMemoryLedger([closing, claimed]), page(change_row(7))))[1]
    assert [(s.since, s.writer) for s in steps.changes] == [
        ("2026-12-30T20:10:00Z", None)
    ]
    only_end = line("20:10:00", "TERMINAL", "read-one", "pr=alpha#7", "outcome=failed")
    assert listed([only_end]) == []


def test_work_drive_state_from_rows_claim_with_no_run_lives_until_its_time_is_over() -> (
    None
):
    claimed = line("20:30:00", "CLAIM", "read-one", "pr=alpha#7")
    # The claim is 1800 seconds old at the tick.
    assert listed([end("alpha#7"), claimed], claim_without_run_seconds=1801) == [
        (7, "claimed", "reader", False)
    ]
    # Unnamed in the record, the contract's time holds it.
    assert listed([end("alpha#7"), claimed]) == [(7, "claimed", "reader", False)]
    assert listed([end("alpha#7"), claimed], claim_without_run_seconds=1800) == [
        (7, "reader_due", "reader", True)
    ]


def test_work_drive_places_once_claim_with_no_run_past_its_time_is_not_alive() -> None:
    old = line("18:00:00", "CLAIM", "reading2-old")
    young = line("20:30:00", "CLAIM", "reading2-young")
    steps = run(node(InMemoryLedger([end("alpha#7"), old, young]), page(change_row(7))))
    assert steps[1].live_job_lanes == ("reading2-young",)
    at_the_bound = overlay_declaration().model_copy(
        update={"claim_without_run_seconds": 1800}
    )
    ledger = InMemoryLedger([end("alpha#7"), young])
    bound = run(node(ledger, page(change_row(7)), declaration=at_the_bound))[1]
    assert bound.live_job_lanes == ()


def test_work_drive_next_step_record_naming_no_author_plans_nothing() -> None:
    declaration = overlay_declaration().model_dump(exclude={"planned_authors"})
    steps = run(
        node(
            InMemoryLedger([end("alpha#7")]),
            page(change_row(7)),
            declaration=ModelWorkDriveScheduleOverlay.model_validate(declaration),
        )
    )[1]
    assert [(s.reason, s.due) for s in steps.changes] == [("author_not_ours", False)]


class AnyRowType(InMemoryLedger):
    """A record whose claim page also returns a row of another type."""

    def __init__(self, lines: Sequence[str], extra: str) -> None:
        super().__init__(lines)
        self.extra = InMemoryLedger([extra])

    def read(self, query: ModelLedgerQuery) -> ModelLedgerRead:
        found = super().read(query)
        if query.row_type != "CLAIM":
            return found
        rows = self.extra.read(query.model_copy(update={"row_type": "STATUS"})).rows
        return found.model_copy(update={"rows": (*found.rows, *rows)})


def test_work_drive_places_once_only_a_claim_is_a_job_alive() -> None:
    status = line("20:30:00", "STATUS", "reading2-status")
    young = line("20:30:00", "CLAIM", "reading2-young")
    ledger = AnyRowType([end("alpha#7"), young], status)
    steps = run(node(ledger, page(change_row(7))))[1]
    assert steps.live_job_lanes == ("reading2-young",)


def _blocked_end(stamp: str, lane: str, *cells: str) -> str:
    return line(stamp, "TERMINAL", lane, "outcome=blocked", "pr=alpha#7", *cells)


def _sides(lines: Sequence[str], seen: ModelPrStateRow | None = None) -> list[str]:
    """The reason of the change, marked where it stands on the blocked list."""
    steps = run(node(InMemoryLedger(lines), page(seen or change_row(7))))[1]
    assert not any(s.due for s in steps.blocked)
    return [f"blocked:{s.reason}" for s in steps.blocked] + [
        s.reason for s in steps.changes
    ]


def test_work_drive_state_from_rows_a_blocked_end_wins_until_it_is_cleared() -> None:
    claimed = line("20:00:00", "CLAIM", "build-one", "pr=alpha#7")
    headless = _blocked_end("20:22:40", "build-one")
    at_head = _blocked_end("20:22:40", "build-one", f"head={HEAD}")
    blocked = ["blocked:writer_blocked"]
    # A missing head cell never turns blocked into due, and neither does a newer live head.
    assert _sides([claimed, headless]) == blocked
    assert _sides([end("alpha#7", stamp="20:00:00"), headless]) == blocked
    assert _sides([at_head], change_row(7, head_sha=NEW_HEAD)) == blocked
    # A writer's later end that is not blocked clears it: the blocked lane, or a lane that brings a new head.
    again = end("alpha#7", stamp="20:30:00")
    pushed = line(
        "20:30:00",
        "TERMINAL",
        "build-two",
        "outcome=done",
        "pr=alpha#7",
        f"head={NEW_HEAD}",
    )
    moved = change_row(7, head_sha=NEW_HEAD)
    assert _sides([at_head, again]) == ["reader_due"]
    assert _sides([at_head, pushed], moved) == ["reader_due"]
    assert _sides([pushed, _blocked_end("20:40:00", "read-one")], moved) == blocked
    # A reading without a verdict ends no block, and neither does a verdict on the blocked head.
    assert _sides([at_head, end("alpha#7", stamp="20:30:00", lane="read-one")]) == (
        blocked
    )
    assert _sides([at_head, reading("20:30:00", "read-one", "verdict=accepted")]) == (
        blocked
    )
    # A verdict on a newer head ends it.
    newer = pushed.replace("build-two", "read-one") + " | verdict=accepted"
    assert _sides([at_head, newer], moved) == ["writer_unseen"]
    # So does an orchestrator row that names the change, by a pr cell or in its text, and no other lane's row.
    order = "2026-12-30T20:50:00Z | MSG | from=orchestrator-1 | pr=alpha#7 | cleared"
    assert _sides([at_head, order], moved) == ["reader_due"]
    assert _sides([at_head, order]) == ["writer_not_finished"]
    ruling = line("20:50:00", "RULING", "orchestrator-1", "pr=alpha#7")
    assert _sides([at_head, ruling]) == ["writer_not_finished"]
    for named in ("alpha#7", "example-org/alpha#7"):
        text = f"2026-12-30T20:50:00Z | MSG | from=orchestrator-1 | {named}: go on."
        assert _sides([at_head, text]) == ["writer_not_finished"], named
    for other in (
        order.replace("orchestrator-1", "read-one"),
        order.replace("alpha#7", "alpha#8"),
        order.replace("alpha#7", "alpha#70"),
        order.replace("alpha#7", "other-alpha#7"),
        order.replace("alpha#7", "other-org/alpha#7"),
        order.replace("20:50:00", "20:10:00"),
    ):
        assert _sides([at_head, other]) == blocked, other


#: A row of the record as the orchestrator wrote it, without its principal, delivery and author cells and cut after its rule.
_ORCHESTRATOR_ROW = (
    "2027-01-02T09:18:18Z | MSG | from=orchestrator-31d9-swarm | id=2027-01-02T09:18:18Z-orchestrator-31d9-swarm"
    " | to=labplan-1010 | ticket=OMN-28857 | P0, omnimarket#9915"
    " 3129f41e, refused 09:17Z for one red test. My rule, settled: the test is right, the code changes. A writer"
    " block ends only by a later end row of a WRITER that is not blocked, by a reader end row WITH a verdict on a"
    " newer head, or by an orchestrator row that names the change."
)


def test_work_drive_state_from_rows_a_real_orchestrator_row_clears_by_its_text() -> (
    None
):
    ended = (
        "2027-01-02T07:23:47Z | TERMINAL | lane=build-one | outcome=blocked"
        f" | pr=omnimarket#9915 | head={HEAD}"
    )
    at = datetime(2027, 1, 2, 9, 30, tzinfo=UTC)
    seen = page(change_row(9915, "OmniNode-ai/omnimarket", observed_at=at))
    declaration = overlay_declaration().model_copy(
        update={"repositories": ("OmniNode-ai/omnimarket",)}
    )
    blocked = run(node(InMemoryLedger([ended]), seen, declaration=declaration), at)[1]
    assert [s.reason for s in blocked.blocked] == ["writer_blocked"]
    ledger = InMemoryLedger([ended, _ORCHESTRATOR_ROW])
    cleared = run(node(ledger, seen, declaration=declaration), at)[1]
    assert cleared.blocked == ()
    assert [(s.number, s.reason) for s in cleared.changes] == [
        (9915, "writer_not_finished")
    ]


def test_work_drive_next_step_blocked_change_reaches_the_orchestrator_list() -> None:
    ended = _blocked_end("20:22:40", "build-one", f"head={HEAD}")
    steps = run(node(InMemoryLedger([ended]), page(change_row(7))))[1]
    assert steps.changes == ()
    raised = place(queue(), steps).exceptions
    assert [(e.number, e.reason) for e in raised] == [(7, "writer_blocked")]


def test_work_drive_unread_is_named_a_newer_clear_end_replaces_an_unclear_one() -> None:
    cell = several("alpha#7", f"head={'b' * 40},{HEAD}")
    clear = end("alpha#7", stamp="20:30:00")
    pushed = change_row(7, head_sha=NEW_HEAD)
    assert listed([cell, clear], pushed) == [(7, "reader_due", "reader", True)]
    # An unclear row newer than the clear one still cannot be told.
    again = cell.replace("20:22:40", "20:40:00")
    assert listed([cell, clear, again], pushed) == [
        (7, "head_unread", "orchestrator", False)
    ]
