# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Item owner dispatch (OMN-25981): the fold, one owner per item, the rebinding and the unowned reading."""

from __future__ import annotations

import json
import re
import subprocess
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerStateEntity,
    ModelWorkLedgerStatePage,
    ModelWorkLedgerStateQuery,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.inmemory_adapters import (
    InMemoryBriefPreparer,
)
from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelPlaceOutcome,
)
from omnimarket.nodes.node_item_owner_dispatch_effect import (
    runtime_item_owner_dispatch as runtime,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.adapters.inmemory_adapters import (
    InMemoryLedger,
    InMemoryPlanOwner,
    InMemoryReservation,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.adapters.runtime_adapters import (
    LedgerQueryRows,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers import (
    handler_item_owner_dispatch,
    handler_unowned_reading,
    item_fold,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.handler_item_owner_dispatch import (
    HandlerItemOwnerDispatch,
    live_claim_rows,
    tracker_items,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.handler_unowned_reading import (
    EXIT_CODES,
    HandlerUnownedReading,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.handlers.item_fold import (
    fold_items,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.models import (
    EnumItemSource,
    EnumItemState,
    EnumOwnerSkip,
    EnumReadingVerdict,
    ModelItemOwnerRequest,
    ModelItemOwnerResult,
    ModelOwnerPlaced,
    ModelUnownedReading,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.overlay import (
    ModelItemOwnerOverlay,
)
from omnimarket.nodes.node_item_owner_dispatch_effect.protocols import (
    LedgerUnreadableError,
)
from omnimarket.nodes.node_open_work_roll_compute.handlers.handler_open_work_roll import (
    HandlerOpenWorkRoll,
)
from omnimarket.nodes.node_open_work_roll_compute.models import (
    ModelOpenWorkRollRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    FakeStateReader,
    claim_entity,
    record,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    node as ledger_node,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    request as ledger_request,
)

pytestmark = pytest.mark.unit

NODE = Path(item_fold.__file__).resolve().parents[1]
OVERLAY = ModelItemOwnerOverlay.model_validate(
    yaml.safe_load((NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
)
POLICY = OVERLAY.policy
T0 = datetime(2026, 11, 19, 12, 0, 0, tzinfo=UTC)

BLOCKED = (
    "2026-11-19T11:00:00Z | TERMINAL | lane=fix-a-1000 | ticket=OMN-500 | pr=omnimarket#1 | "
    "outcome=blocked | friction=none | blocked on the broker login"
)
RULING = (
    "2026-11-19T11:01:00Z | RULING | lane=orchestrator-x | ticket=OMN-501 | kind=process | "
    'mechanism-pending=2026-11-19T11:01:00Z | "Make it mechanical."'
)
CAPTURE = (
    "2026-11-19T11:02:00Z | STATUS | lane=operator-capture | kind=ask | item=cap-0123456789 | "
    'ask=ask-0123456789 | state=open | actor=script:handler-capture-process | capture=abc | "Do the thing."'
)
PLAN_RULE = "ledger-cutover-owner"


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class ClaimingPlacer:
    """The remote-lane runner's visible effect: one CLAIM per started lane, carrying the item's cause."""

    def __init__(self, ledger: InMemoryLedger, clock: Clock) -> None:
        self.ledger = ledger
        self.clock = clock
        self.placed: list[tuple[str, ...]] = []
        self.lock = threading.Lock()

    def place(self, argv: tuple[str, ...]) -> ModelPlaceOutcome:
        lane = argv[argv.index("--lane") + 1]
        cause = argv[argv.index("--cause") + 1]
        with self.lock:
            self.placed.append(argv)
        self.ledger.append(
            f"{_stamp(self.clock())} | CLAIM | lane={lane} | ticket=OMN-1 | actor=script:onex-remote-lane | "
            f"model=sonnet | cause={cause} | remote lane"
        )
        return ModelPlaceOutcome(started=True, detail="placed")


def _handler(
    ledger: InMemoryLedger,
    clock: Clock,
    placer: ClaimingPlacer,
    *,
    reservation: InMemoryReservation | None = None,
    plan: InMemoryPlanOwner | None = None,
    claim_page: handler_item_owner_dispatch.ClaimPage | None = None,
) -> HandlerItemOwnerDispatch:
    return HandlerItemOwnerDispatch(
        overlay=OVERLAY,
        rows=ledger,
        plan_owner=plan or InMemoryPlanOwner(),
        reservation=reservation or InMemoryReservation(),
        briefs=InMemoryBriefPreparer(),
        runner=placer,
        appender=ledger,
        runner_path="/runner/onex_remote_lane.py",
        claude_dir="",
        clock=clock,
        tracker=HandlerOpenWorkRoll().handle,
        claim_page=claim_page,
    )


def _owned_rows(ledger: InMemoryLedger) -> list[str]:
    return [
        row
        for row in ledger.rows
        if f"lane={POLICY.node_lane}" in row and "state=owned" in row
    ]


# --- criterion 1: one item per source event, deterministic id, replay adds none ---------------------------------


def test_four_sources_fold_to_four_items_and_a_replay_adds_none() -> None:
    rows = (BLOCKED, RULING, CAPTURE)
    first = fold_items(rows, (PLAN_RULE,), _stamp(T0), POLICY)
    assert sorted(item.source for item in first.items) == sorted(
        source for source in EnumItemSource if source is not EnumItemSource.TRACKER
    )
    assert all(item.state is EnumItemState.OPEN for item in first.items)
    assert {
        item.item_id
        for item in first.items
        if item.source is EnumItemSource.OPERATOR_CAPTURE
    } == {"cap-0123456789"}
    replay = fold_items(
        rows + rows, (PLAN_RULE, PLAN_RULE), _stamp(T0 + timedelta(minutes=5)), POLICY
    )
    assert {item.item_id for item in replay.items} == {
        item.item_id for item in first.items
    }
    assert len(replay.items) == 4


def test_a_successor_claim_a_mechanism_correction_and_a_closed_ask_end_their_items() -> (
    None
):
    rows = (
        BLOCKED,
        RULING,
        CAPTURE,
        "2026-11-19T11:30:00Z | CLAIM | lane=fix-a-1130 | ticket=OMN-500 | actor=codex | model=x | next lane",
        "2026-11-19T11:31:00Z | CORRECTION | lane=orchestrator-x | corrects=2026-11-19T11:01:00Z | "
        "mechanism=omnimarket/src/x.py | wired",
        "2026-11-19T11:32:00Z | STATUS | lane=operator-capture | item=cap-0123456789 | state=done | done",
    )
    items = fold_items(rows, (), _stamp(T0), POLICY).items
    assert len(items) == 3
    assert all(item.state is EnumItemState.DONE for item in items)


# --- criterion 2: exactly one owner lane, owner written onto the item -----------------------------------------


def test_one_owner_per_item_over_two_ticks_places_one_lane_and_one_owned_row() -> None:
    ledger = InMemoryLedger((BLOCKED,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    first = _handler(ledger, clock, placer).handle(
        ModelItemOwnerRequest(run_id="wf-1/run-a")
    )
    assert [p.started for p in first.placed] == [True]
    clock.at = T0 + timedelta(minutes=15)
    second = _handler(ledger, clock, placer).handle(
        ModelItemOwnerRequest(run_id="wf-2/run-b")
    )
    rerun = _handler(ledger, clock, placer).handle(
        ModelItemOwnerRequest(run_id="wf-2/run-b")
    )
    assert second.placed == ()
    assert rerun.placed == ()
    assert len(placer.placed) == 1
    owned = _owned_rows(ledger)
    assert len(owned) == 1
    item = first.items[0]
    lane = first.placed[0].lane
    assert f"item={item.item_id}" in owned[0]
    assert f"owner={lane}" in owned[0]
    assert f"rev={item.revision}" in owned[0]
    assert "run=wf-1/run-a" in owned[0]
    assert "gen=1" in owned[0]
    after = fold_items(tuple(ledger.rows), (), _stamp(clock.at), POLICY).items[0]
    assert after.state is EnumItemState.OWNED
    assert after.running_lane == lane == after.accountable_owner


def test_one_owner_per_item_across_two_concurrent_runs() -> None:
    ledger = InMemoryLedger((BLOCKED,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    reservation = InMemoryReservation()
    gate = threading.Barrier(2)

    class RacingRows:
        """Both runs read the rows before either places: the race the reservation must decide."""

        def __init__(self) -> None:
            self.calls = 0

        def read(self) -> tuple[str, ...]:
            self.calls += 1
            rows = ledger.read()
            if self.calls == 1:
                gate.wait(timeout=10)
            return rows

    results: list[ModelItemOwnerResult] = []

    def run(name: str) -> None:
        handler = HandlerItemOwnerDispatch(
            overlay=OVERLAY,
            rows=RacingRows(),
            plan_owner=InMemoryPlanOwner(),
            reservation=reservation,
            briefs=InMemoryBriefPreparer(),
            runner=placer,
            appender=ledger,
            runner_path="/runner/onex_remote_lane.py",
            claude_dir="",
            clock=clock,
            tracker=HandlerOpenWorkRoll().handle,
        )
        results.append(handler.handle(ModelItemOwnerRequest(run_id=name)))

    threads = [threading.Thread(target=run, args=(f"run-{n}",)) for n in (1, 2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(results) == 2
    assert len(placer.placed) == 1
    assert len(_owned_rows(ledger)) == 1
    assert sorted(len(r.placed) for r in results) == [0, 1]
    assert any(
        (item, EnumOwnerSkip.RESERVED) in r.skipped
        for r in results
        for item in [r.items[0].item_id]
    )


# --- criterion 3: a live CLAIM or an item younger than the bound gets no lane ---------------------------------


def test_an_item_whose_owner_holds_a_live_claim_gets_no_lane() -> None:
    item_id = fold_items((BLOCKED,), (), _stamp(T0), POLICY).items[0].item_id
    ledger = InMemoryLedger(
        (
            BLOCKED,
            f"2026-11-19T11:40:00Z | CLAIM | lane=someone-1140 | ticket=OMN-9 | actor=x | model=x | "
            f"cause={POLICY.cause_prefix}:{item_id} | took it by hand",
        )
    )
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    result = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r"))
    assert result.placed == ()
    assert placer.placed == []
    assert result.skipped == ((item_id, EnumOwnerSkip.RUNNING),)
    assert result.items[0].running_lane == "someone-1140"


def test_an_item_at_29_minutes_gets_no_lane() -> None:
    ledger = InMemoryLedger((BLOCKED,))
    clock = Clock(datetime(2026, 11, 19, 11, 29, 0, tzinfo=UTC))
    placer = ClaimingPlacer(ledger, clock)
    result = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r"))
    assert result.placed == ()
    assert placer.placed == []
    assert [skip for _, skip in result.skipped] == [EnumOwnerSkip.YOUNG]


# --- criterion 4: a blocked TERMINAL of the owner lane keeps the accountable owner and rebinds once -------------


def test_a_blocked_owner_lane_leaves_the_accountable_owner_and_the_next_tick_past_the_bound_rebinds() -> (
    None
):
    ledger = InMemoryLedger((BLOCKED,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    first = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r1"))
    lane = first.placed[0].lane
    ended = T0 + timedelta(minutes=10)
    ledger.append(
        f"{_stamp(ended)} | TERMINAL | lane={lane} | ticket=OMN-1 | outcome=blocked | friction=none | stuck"
    )
    clock.at = ended + timedelta(minutes=1)
    item = fold_items(tuple(ledger.rows), (), _stamp(clock.at), POLICY).items
    assert len(item) == 1, "the owner lane's own blocked TERMINAL is not a second item"
    assert item[0].accountable_owner == lane
    assert item[0].running_lane is None
    assert item[0].state is EnumItemState.OPEN
    assert item[0].unowned_since == _stamp(ended)
    young = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r2"))
    assert young.placed == ()
    clock.at = ended + timedelta(minutes=31)
    later = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r3"))
    again = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r3"))
    assert len(later.placed) == 1
    assert later.placed[0].lane.endswith("-g2")
    assert later.placed[0].lane != lane
    assert again.placed == ()
    assert len(placer.placed) == 2
    assert len(_owned_rows(ledger)) == 2


def test_a_placement_that_failed_appends_no_owner_and_is_retried() -> None:
    ledger = InMemoryLedger((BLOCKED,))
    clock = Clock(T0)

    class Failing:
        def place(self, argv: tuple[str, ...]) -> ModelPlaceOutcome:
            return ModelPlaceOutcome(started=False, detail="no host")

    handler = HandlerItemOwnerDispatch(
        overlay=OVERLAY,
        rows=ledger,
        plan_owner=InMemoryPlanOwner(),
        reservation=InMemoryReservation(),
        briefs=InMemoryBriefPreparer(),
        runner=Failing(),
        appender=ledger,
        runner_path="/r",
        claude_dir="",
        clock=clock,
        tracker=HandlerOpenWorkRoll().handle,
    )
    result = handler.handle(ModelItemOwnerRequest(run_id="r"))
    assert [p.skip for p in result.placed] == [EnumOwnerSkip.PLACEMENT_FAILED]
    assert _owned_rows(ledger) == []
    placer = ClaimingPlacer(ledger, clock)
    retried = _handler(ledger, clock, placer).handle(ModelItemOwnerRequest(run_id="r2"))
    assert [p.started for p in retried.placed] == [True]


# --- criterion 5 and AC2: the reading -------------------------------------------------------------------------


def _reading(
    ledger: InMemoryLedger, at: datetime, plan: InMemoryPlanOwner | None = None
) -> ModelUnownedReading:
    return HandlerUnownedReading(
        live_rows=partial(live_claim_rows, policy=POLICY),
        overlay=OVERLAY,
        rows=ledger,
        plan_owner=plan or InMemoryPlanOwner(),
        appender=ledger,
        clock=Clock(at),
    ).read()


def test_unowned_reading_is_finding_past_the_bound_and_fails() -> None:
    ledger = InMemoryLedger((BLOCKED,))
    reading = _reading(ledger, T0)
    assert reading.verdict is EnumReadingVerdict.FINDING
    assert EXIT_CODES[reading.verdict] != 0
    assert len(reading.unowned) == 1
    row = ledger.rows[-1]
    assert row == reading.status_row
    assert f"lane={POLICY.node_lane}" in row
    assert "verdict=FINDING" in row
    assert " | STATUS | " in row


def test_unowned_reading_is_unread_when_the_facts_cannot_be_read() -> None:
    ledger = InMemoryLedger((BLOCKED,))
    ledger.unreadable = "bus down"
    reading = _reading(ledger, T0)
    assert reading.verdict is EnumReadingVerdict.UNREAD
    assert EXIT_CODES[reading.verdict] != 0
    plan = InMemoryPlanOwner()
    plan.unreadable = "stale answer"
    assert (
        _reading(InMemoryLedger((BLOCKED,)), T0, plan).verdict
        is EnumReadingVerdict.UNREAD
    )


def test_unowned_reading_is_ok_for_a_young_or_owned_item() -> None:
    young = _reading(
        InMemoryLedger((BLOCKED,)), datetime(2026, 11, 19, 11, 29, 0, tzinfo=UTC)
    )
    assert young.verdict is EnumReadingVerdict.OK
    assert EXIT_CODES[young.verdict] == 0
    ledger = InMemoryLedger((BLOCKED,))
    clock = Clock(T0)
    _handler(ledger, clock, ClaimingPlacer(ledger, clock)).handle(
        ModelItemOwnerRequest(run_id="r")
    )
    owned = _reading(ledger, T0 + timedelta(minutes=45))
    assert owned.verdict is EnumReadingVerdict.OK
    assert owned.unowned == ()


# --- AC3: the owner binding never admits or refuses work ------------------------------------------------------

_VERDICT_WORDS = re.compile(r"admit|admission|refus|reject|deny|denied", re.IGNORECASE)


def test_never_admits_or_refuses_any_lane_ruling_or_plan_step() -> None:
    for enum in (EnumOwnerSkip, EnumReadingVerdict, EnumItemState):
        assert not [member for member in enum if _VERDICT_WORDS.search(member.value)]
    for model in (ModelItemOwnerResult, ModelOwnerPlaced, ModelUnownedReading):
        assert not [name for name in model.model_fields if _VERDICT_WORDS.search(name)]
    for module in (
        item_fold,
        handler_item_owner_dispatch,
        handler_unowned_reading,
    ):
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        assert not _VERDICT_WORDS.search(source), module.__name__
    ledger = InMemoryLedger((BLOCKED, RULING, CAPTURE))
    clock = Clock(T0 + timedelta(hours=2))
    placer = ClaimingPlacer(ledger, clock)
    reservation = InMemoryReservation()
    plan = InMemoryPlanOwner((PLAN_RULE,))
    handler = _handler(ledger, clock, placer, reservation=reservation, plan=plan)
    result = handler.handle(ModelItemOwnerRequest(run_id="r"))
    assert len(result.items) == 4, "every source event is an item, whatever it says"
    assert {item.item_id for item in result.items} == {
        p.item_id for p in result.placed
    } | {item for item, _ in result.skipped}


def test_contract_terminal_event_is_the_dispatch_completed_topic_the_broker_acl_may_write() -> (
    None
):
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    completed = "onex.evt.omnimarket.item-owner-dispatch-completed.v1"
    assert contract["terminal_event"] == completed
    assert contract["topics"]["dispatch_completed"] == completed
    assert completed in contract["externally_consumed_topics"]
    writes = {
        grant["name"]
        for acl in contract["broker_acl_grants"]
        for grant in acl["grants"]
        if grant["operation"] == "WRITE"
    }
    assert completed in writes


# --- a process ruling carrying only a mechanism ticket is an item (source b) -------------------------------------

TICKET_RULING = (
    "2026-11-19T11:01:00Z | RULING | lane=orchestrator-x | principal=p | ticket=OMN-501 | question=q | "
    'kind=process | mechanism-ticket=OMN-502 | req=abc | via=bus:h | "Make it mechanical."'
)
DECISION_RULING = TICKET_RULING.replace("kind=process", "kind=decision").replace(
    " | mechanism-ticket=OMN-502", ""
)


def test_one_owner_per_item_for_a_process_ruling_carrying_a_mechanism_ticket() -> None:
    items = fold_items((TICKET_RULING,), (), _stamp(T0), POLICY).items
    assert [(i.source, i.state) for i in items] == [
        (EnumItemSource.RULING, EnumItemState.OPEN)
    ]
    ledger = InMemoryLedger((TICKET_RULING,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    first = _handler(ledger, clock, placer).handle(
        ModelItemOwnerRequest(run_id="wf-1/run-a")
    )
    clock.at = T0 + timedelta(minutes=15)
    second = _handler(ledger, clock, placer).handle(
        ModelItemOwnerRequest(run_id="wf-2/run-b")
    )
    assert len(first.placed) == 1
    assert second.placed == ()
    assert len(_owned_rows(ledger)) == 1


def test_a_decision_ruling_and_a_corrected_ticket_ruling_end_no_open_item() -> None:
    assert fold_items((DECISION_RULING,), (), _stamp(T0), POLICY).items == ()
    correction = (
        "2026-11-19T11:31:00Z | CORRECTION | lane=orchestrator-x | corrects=2026-11-19T11:01:00Z | "
        "mechanism=omnimarket/src/x.py | wired"
    )
    items = fold_items((TICKET_RULING, correction), (), _stamp(T0), POLICY).items
    assert [i.state for i in items] == [EnumItemState.DONE]


# --- AC6: the tracker's next step is an item, keyed by the row id -------------------------------------------------

TRACKER = (
    "## Open\n\n"
    "| Item | Owner | Next check | Notes |\n"
    "| --- | --- | --- | --- |\n"
    "| W101 | planner-session (live) | 2026-11-19T16:00Z | next: read the receipt [checked 11:00Z old] |\n"
    "| W102 | planner-session (live) | DONE 2026-11-19T10:00Z | finished |\n"
    "| W103 | operator-park 2026-11-30 | 2026-11-19T16:00Z | waits for a decision |\n"
    "| W104 | planner-session (live) | 2026-11-19T16:00Z |  |\n"
)
SESSION = "2026-11-19T10:00:00Z | CLAIM | lane=planner-session | ticket=OMN-1 | actor=x | model=x | plans the rows"


def _tracker_run(
    ledger: InMemoryLedger,
    clock: Clock,
    placer: ClaimingPlacer,
    table: str = TRACKER,
    *,
    dry_run: bool = False,
) -> ModelItemOwnerResult:
    return _handler(ledger, clock, placer).handle(
        ModelItemOwnerRequest(run_id="r", dry_run=dry_run, tracker_table=table)
    )


def test_item_owner_dispatch_tracker_next_step_owned_only_by_a_session_is_one_item_and_one_lane() -> (
    None
):
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    first = _tracker_run(ledger, clock, placer)
    assert [(i.source, i.source_ref, i.state) for i in first.items] == [
        (EnumItemSource.TRACKER, "tracker row W101", EnumItemState.OPEN)
    ]
    assert first.items[0].summary == "next: read the receipt"
    assert first.placed == (), "an item first seen now is younger than the bound"
    clock.at = T0 + timedelta(minutes=31)
    second = _tracker_run(ledger, clock, placer)
    assert [p.started for p in second.placed] == [True]
    clock.at = T0 + timedelta(minutes=46)
    third = _tracker_run(ledger, clock, placer)
    reworded = _tracker_run(
        ledger, clock, placer, TRACKER.replace("read the receipt", "read it again")
    )
    assert third.placed == ()
    assert reworded.placed == ()
    assert reworded.items[0].revision == first.items[0].revision
    assert len(placer.placed) == 1
    assert len([r for r in ledger.rows if "kind=item" in r]) == 1


def test_item_owner_dispatch_tracker_next_step_named_by_a_live_lane_is_owned() -> None:
    claim = "2026-11-19T11:00:00Z | CLAIM | lane=rows-1100 | ticket=OMN-1 | actor=x | model=x | rows W101, W1010"
    ledger = InMemoryLedger((SESSION, claim))
    clock = Clock(T0)
    result = _tracker_run(ledger, clock, ClaimingPlacer(ledger, clock))
    assert [(i.state, i.running_lane) for i in result.items] == [
        (EnumItemState.OWNED, "rows-1100")
    ]
    rows = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(table_text=TRACKER, now=_stamp(T0))
    )
    other = tracker_items(
        (claim.replace("W101, W1010", "W1010"),), rows.open_rows, _stamp(T0), POLICY
    )
    assert [i.state for i in other] == [EnumItemState.OPEN]


def test_item_owner_dispatch_tracker_next_step_failed_or_ended_lane_gives_the_next_generation() -> (
    None
):
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    _tracker_run(ledger, clock, placer)
    clock.at = T0 + timedelta(minutes=31)
    lane = _tracker_run(ledger, clock, placer).placed[0].lane
    ledger.append(
        f"{_stamp(clock.at)} | TERMINAL | lane={lane} | ticket=OMN-1 | outcome=blocked | friction=none | stuck"
    )
    clock.at += timedelta(minutes=31)
    again = _tracker_run(ledger, clock, placer)
    assert len(again.placed) == 1
    assert again.placed[0].lane.endswith("-g2")
    assert again.placed[0].lane != lane


def test_item_owner_dispatch_tracker_next_step_dry_run_writes_nothing() -> None:
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    result = _tracker_run(ledger, clock, ClaimingPlacer(ledger, clock), dry_run=True)
    assert len(result.items) == 1
    assert ledger.rows == [SESSION]


def test_item_owner_dispatch_tracker_next_step_ended_naming_lane() -> None:
    claim = "2026-11-19T11:00:00Z | CLAIM | lane=rows-1100 | ticket=OMN-1 | actor=x | model=x | rows W101"
    ledger = InMemoryLedger((SESSION, claim))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    live = _tracker_run(ledger, clock, placer)
    assert live.items[0].running_lane == "rows-1100"
    ended = T0 + timedelta(minutes=45)
    ledger.append(
        f"{_stamp(ended)} | TERMINAL | lane=rows-1100 | ticket=OMN-1 | outcome=done | friction=none | finished"
    )
    clock.at = ended + timedelta(minutes=1)
    young = _tracker_run(ledger, clock, placer)
    assert young.items[0].state is EnumItemState.OPEN
    assert young.items[0].running_lane is None
    assert young.items[0].unowned_since == _stamp(ended)
    assert young.placed == ()
    clock.at = ended + timedelta(minutes=31)
    due = _tracker_run(ledger, clock, placer)
    assert [p.started for p in due.placed] == [True]
    assert len(placer.placed) == 1


@pytest.mark.parametrize(
    ("header", "cells", "expected"),
    [
        ("Next check", "2026-11-19T16:00Z", []),
        ("Next check | Priority", "2026-11-19T16:00Z | P1", []),
        ("Notes | Next check", "read it | 2026-11-19T16:00Z", ["read it"]),
        (
            "Notes | Next step | Next check",
            "old | do it | 2026-11-19T16:00Z",
            ["do it"],
        ),
    ],
)
def test_item_owner_dispatch_tracker_next_step_columns(
    header: str, cells: str, expected: list[str]
) -> None:
    table = (
        f"## Open\n| Item | Owner | {header} |\n"
        f"| --- | --- | {' | '.join('---' for _ in header.split('|'))} |\n"
        f"| W201 | planner-session | {cells} |\n"
    )
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    result = _tracker_run(ledger, clock, ClaimingPlacer(ledger, clock), table)
    assert [i.summary for i in result.items] == expected
    assert len(ledger.rows) == 1 + len(expected)


@pytest.mark.parametrize("named", [False, True], ids=["placed", "named"])
def test_item_owner_dispatch_tracker_next_step_outlives_ledger_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, named: bool
) -> None:
    """Exercise the runtime's bounded rows and a paged open-claims answer with original claim text."""
    ledger = InMemoryLedger((SESSION,))
    if named:
        ledger.append(
            "2026-11-19T11:00:00Z | CLAIM | lane=other | ticket=OMN-1 | actor=x | model=x | rows W101"
        )
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)

    def query(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        payload = json.loads(str(kwargs["input"]))
        assert "--stdin" in argv
        if payload["query"] == "open-claims":
            since = payload["claims_since"]
            assert since == _stamp(clock.at - timedelta(hours=POLICY.claim_live_hours))
            claims = [
                row for row in ledger.rows if " | CLAIM | " in row and row[:20] >= since
            ]
            cursor = payload.get("cursor")
            page = claims[1:] if cursor else claims[:1]
            entities = tuple(
                claim_entity().model_copy(update={"opened_row": record(row, str(n))})
                for n, row in enumerate(page)
            )
            reader = FakeStateReader(entities, has_more=not cursor and len(claims) > 1)
            answer = ledger_node(reader).handle(
                ledger_request(EnumWorkLedgerQueryKind.OPEN_CLAIMS, cursor=cursor)
            )
        else:
            (kind,) = payload["kinds"]
            since = payload["since"]
            assert since == _stamp(
                clock.at - timedelta(hours=OVERLAY.ledger.lookback_hours)
            )
            recent = [
                row
                for row in ledger.rows
                if row[:20] >= since and f" | {kind} | " in row
            ]
            answer = ModelWorkLedgerQueryResult(
                query=EnumWorkLedgerQueryKind.ROWS,
                correlation_id=CORRELATION,
                window_since=datetime.fromisoformat(since),
                window_until=clock.at,
                rows=tuple(record(row, str(n)) for n, row in enumerate(recent)),
                matched=len(recent),
            )
        return subprocess.CompletedProcess(argv, 0, answer.model_dump_json(), "")

    monkeypatch.setattr(runtime, "LedgerQueryRows", partial(LedgerQueryRows, run=query))
    monkeypatch.setattr(runtime, "CommandRowAppender", lambda _settings: ledger)
    monkeypatch.setattr(
        runtime, "LaneBriefPreparer", lambda *_a, **_kw: InMemoryBriefPreparer()
    )
    monkeypatch.setattr(runtime, "SubprocessLanePlacer", lambda *_a: placer)
    overlay = OVERLAY.model_copy(update={"backend": "runtime"})
    request = ModelItemOwnerRequest(run_id="tick", tracker_table=TRACKER)

    def handlers() -> tuple[HandlerItemOwnerDispatch, HandlerUnownedReading]:
        return runtime.build_handlers(
            overlay,
            root=tmp_path,
            environ={overlay.dispatch.runner_env: str(tmp_path / "runner")},
            clock=clock,
        )

    first = handlers()[0].handle(request)
    assert first.placed == ()
    clock.at += timedelta(minutes=31)
    second = handlers()[0].handle(request)
    assert len(second.placed) == (0 if named else 1)
    expected_lane = "other" if named else second.placed[0].lane
    for _ in range(2):
        clock.at += timedelta(hours=OVERLAY.ledger.lookback_hours + 1)
        aged = handlers()[0].handle(request)
        assert aged.items[0].running_lane == expected_lane
        clock.at += timedelta(minutes=31)
        owner, reading = handlers()
        result = reading.read(dry_run=True, tracker_table=TRACKER)
        assert result.verdict is EnumReadingVerdict.OK
        assert result.items_read == 1
        again = owner.handle(request)
        assert again.placed == ()
        assert again.items[0].running_lane == expected_lane
    assert len(placer.placed) == (0 if named else 1)


@pytest.mark.parametrize("fault", ["incomplete", "repeated-cursor", "wrong-query"])
def test_item_owner_dispatch_tracker_next_step_unread_claims(fault: str) -> None:
    pages = iter([None, "same"])

    def page(cursor: str | None, claims_since: str) -> ModelWorkLedgerQueryResult:
        assert claims_since
        expected = next(pages)
        assert cursor == expected
        return ModelWorkLedgerQueryResult(
            query=EnumWorkLedgerQueryKind.ROWS
            if fault == "wrong-query"
            else EnumWorkLedgerQueryKind.OPEN_CLAIMS,
            correlation_id=CORRELATION,
            window_since=None,
            window_until=T0,
            matched=1 if fault == "incomplete" else 0,
            next_cursor="same" if fault == "repeated-cursor" else None,
        )

    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    owner = _handler(ledger, clock, ClaimingPlacer(ledger, clock), claim_page=page)
    reading = HandlerUnownedReading(
        live_rows=partial(live_claim_rows, policy=POLICY),
        overlay=OVERLAY,
        rows=ledger,
        plan_owner=InMemoryPlanOwner(),
        appender=None,
        clock=clock,
        tracker_items=owner.read_tracker_items,
    ).read(dry_run=True, tracker_table=TRACKER)
    assert reading.verdict is EnumReadingVerdict.UNREAD
    assert EXIT_CODES[reading.verdict] == 2


def test_item_owner_dispatch_tracker_next_step_unowned_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    first = _tracker_run(ledger, clock, placer)
    table = tmp_path / "tracker.md"
    table.write_text(TRACKER, encoding="utf-8")
    monkeypatch.setattr(runtime, "load_overlay", lambda: OVERLAY)
    monkeypatch.setattr(runtime, "InMemoryLedger", lambda: ledger)
    monkeypatch.setattr(
        runtime, "build_handlers", partial(runtime.build_handlers, clock=clock)
    )
    argv = ["read", "--omni-home", str(tmp_path), "--tracker-file", str(table)]
    before = ledger.read()
    young = runtime.main([*argv, "--dry-run"])
    output = capsys.readouterr().out
    assert young == 0
    assert "verdict=OK unowned=0 items=1 appended=no" in output
    assert ledger.read() == before
    clock.at += timedelta(hours=2)
    overdue = runtime.main(argv)
    output = capsys.readouterr().out
    assert overdue == 1
    assert "verdict=FINDING unowned=1 items=1 appended=yes" in output
    assert f"items={first.items[0].item_id}" in ledger.rows[-1]
    _tracker_run(ledger, clock, placer)
    owned = runtime.main(argv)
    output = capsys.readouterr().out
    assert owned == 0
    assert "verdict=OK unowned=0 items=1 appended=yes" in output
    assert len(placer.placed) == 1


# --- the two ledger reads stay under the read node's answer bound, and a claim has a lane's life -----------------


class PagingClaimReader(FakeStateReader):
    """The store's keyset page of the open claims: it honours the page size, the cursor and ``claims_since``."""

    def read_state_page(
        self, *, query: ModelWorkLedgerStateQuery
    ) -> ModelWorkLedgerStatePage:
        self.queries.append(query)
        kept = [
            e
            for e in self.entities
            if query.claims_since is None or e.opened_at >= query.claims_since
        ]
        if query.after is not None:
            after = (query.after.opened_at, query.after.entity_key)
            kept = [e for e in kept if (e.opened_at, e.entity_key) > after]
        return ModelWorkLedgerStatePage(
            entities=tuple(kept[: query.limit]),
            watermark=T0,
            has_more=len(kept) > query.limit,
            total=len(kept),
            ledger_newest=T0,
        )


def _wide_row(row_type: str, lane: str, at: datetime, text: str = "") -> str:
    return (
        f"{_stamp(at)} | {row_type} | lane={lane} | ticket=OMN-1 | actor=x | model=x | "
        f"{text}{'w' * 1500}"
    )


def _ledger_answers(
    node: HandlerWorkLedgerQuery, sent: list[dict[str, object]]
) -> Callable[..., subprocess.CompletedProcess[str]]:
    """The query command as the deployed one behaves: the real read node, its answer bound included."""

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--stdin" in argv:
            payload = json.loads(str(kwargs["input"]))
        else:
            payload = {
                "query": argv[argv.index("--query") + 1],
                "kinds": [argv[argv.index("--kind") + 1]],
                "since": argv[argv.index("--since") + 1],
                "limit": int(argv[argv.index("--limit") + 1]),
            }
        sent.append(payload)
        answer = node.handle(
            ModelWorkLedgerQueryRequest.model_validate(
                {**payload, "correlation_id": CORRELATION}
            )
        )
        return subprocess.CompletedProcess(argv, 0, answer.model_dump_json(), "")

    return run


def test_item_owner_dispatch_tracker_next_step_open_claims_read_fits_the_answer_bound() -> (
    None
):
    claims = [
        _wide_row("CLAIM", f"lane-{n:03d}", T0 - timedelta(hours=2, seconds=400 - n))
        for n in range(399)
    ]
    claims.append(
        _wide_row("CLAIM", "lane-last", T0 - timedelta(hours=1), "rows W101 ")
    )
    entities = tuple(
        ModelWorkLedgerStateEntity(
            entity_key=f"claim:{n:03d}",
            kind="claim",
            lane=row.split(" | ")[2].removeprefix("lane="),
            ticket="OMN-1",
            opened_at=datetime.fromisoformat(row[:20]),
            opened_row=record(row, f"claim-{n}"),
        )
        for n, row in enumerate(claims)
    )
    sent: list[dict[str, object]] = []
    node = HandlerWorkLedgerQuery(reader=PagingClaimReader(entities), now=lambda: T0)
    adapter = LedgerQueryRows(
        OVERLAY.ledger, Clock(T0), run=_ledger_answers(node, sent)
    )
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    result = _handler(
        ledger,
        clock,
        ClaimingPlacer(ledger, clock),
        claim_page=adapter.claim_page,
    ).handle(ModelItemOwnerRequest(run_id="r", tracker_table=TRACKER))
    assert [(i.state, i.running_lane) for i in result.items] == [
        (EnumItemState.OWNED, "lane-last")
    ]
    assert len(sent) > 1, "the read followed next_cursor"
    assert {p["page_size"] for p in sent} == {OVERLAY.ledger.page_size}
    assert {p["claims_since"] for p in sent} == {
        _stamp(T0 - timedelta(hours=POLICY.claim_live_hours))
    }


def test_item_owner_dispatch_tracker_next_step_rows_read_fits_the_answer_bound() -> (
    None
):
    reader = InMemoryWorkLedgerQueryReader(now=lambda: T0)
    rows = [
        _wide_row(
            "STATUS",
            f"lane-{n:03d}",
            T0 - timedelta(seconds=600 - n),
            text="item=itm-0000000000 | ",
        )
        for n in range(600)
    ]
    for n, row in enumerate(rows):
        reader.ingest({"row_id": f"row-{n}", "raw_row": row, "row_type": "STATUS"})
    sent: list[dict[str, object]] = []
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: T0)
    settings = OVERLAY.ledger.model_copy(update={"kinds": ("STATUS",)})
    run = _ledger_answers(node, sent)
    assert LedgerQueryRows(settings, Clock(T0), run=run).read() == tuple(rows)
    assert len(sent) > 1, "the read followed next_cursor"
    assert {p["page_size"] for p in sent} == {settings.page_size}
    capped = settings.model_copy(update={"row_limit": 599})
    with pytest.raises(LedgerUnreadableError, match="row limit 599"):
        LedgerQueryRows(capped, Clock(T0), run=run).read()


def test_item_owner_dispatch_tracker_next_step_status_read_takes_item_rows_and_fits_the_answer_bound() -> (
    None
):
    reader = InMemoryWorkLedgerQueryReader(now=lambda: T0)
    rows = [
        _wide_row(
            "STATUS",
            f"lane-{n:03d}",
            T0 - timedelta(seconds=600 - n),
            text="items=none | ",
        )
        for n in range(600)
    ]
    item_rows = [
        _wide_row(
            "STATUS",
            f"item-lane-{n}",
            T0 - timedelta(seconds=10 - n),
            text="item=itm-0000000000 | ",
        )
        for n in range(2)
    ]
    for n, row in enumerate(rows):
        reader.ingest({"row_id": f"row-{n}", "raw_row": row, "row_type": "STATUS"})
    for n, row in enumerate(item_rows):
        reader.ingest({"row_id": f"item-row-{n}", "raw_row": row, "row_type": "STATUS"})
    sent: list[dict[str, object]] = []
    node = HandlerWorkLedgerQuery(reader=reader, now=lambda: T0)
    settings = OVERLAY.ledger.model_copy(update={"kinds": ("STATUS",), "row_limit": 5})
    result = LedgerQueryRows(
        settings, Clock(T0), run=_ledger_answers(node, sent)
    ).read()
    assert result == tuple(item_rows)
    assert sent
    assert {p["term"] for p in sent} == {"item="}


def test_item_owner_dispatch_tracker_next_step_aged_out_owner_row_gives_a_new_name() -> (
    None
):
    ledger = InMemoryLedger((SESSION,))
    clock = Clock(T0)
    placer = ClaimingPlacer(ledger, clock)
    _tracker_run(ledger, clock, placer)
    clock.at = T0 + timedelta(minutes=31)
    first_lane = _tracker_run(ledger, clock, placer).placed[0].lane
    assert first_lane.endswith("-g1")
    clock.at = T0 + timedelta(hours=100)
    ledger.rows[:] = [SESSION]
    _tracker_run(ledger, clock, placer)
    clock.at += timedelta(minutes=31)
    placed = _tracker_run(ledger, clock, placer).placed
    assert len(placed) == 1
    assert placed[0].lane.endswith("-g1")
    assert placed[0].lane != first_lane


@pytest.mark.parametrize("live_hours", [2.0, 72.0])
@pytest.mark.parametrize("older", [False, True], ids=["within", "past"])
def test_item_owner_dispatch_tracker_next_step_claim_counts_as_live_for_a_lane_life(
    live_hours: float, older: bool
) -> None:
    """A claim naming the row id, naming the item's cause, or binding it as owner: all age out alike."""
    policy = POLICY.model_copy(update={"claim_live_hours": live_hours})
    claimed = T0 - timedelta(hours=live_hours) - timedelta(seconds=1 if older else -1)
    table = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(table_text=TRACKER, now=_stamp(T0))
    )
    item = item_fold.item_id_for(EnumItemSource.TRACKER, "W101")
    revision = tracker_items((), table.open_rows, _stamp(T0), policy)[0].revision
    named = f"{_stamp(claimed)} | CLAIM | lane=a | ticket=OMN-1 | rows W101"
    caused = (
        f"{_stamp(claimed)} | CLAIM | lane=a | ticket=OMN-1 | "
        f"cause={policy.cause_prefix}:{item} | x"
    )
    bound = (
        f"{_stamp(claimed)} | STATUS | lane={policy.node_lane} | item={item} | "
        f"state=owned | owner=a | rev={revision} | gen=1 | x"
    )
    owner_claim = f"{_stamp(claimed)} | CLAIM | lane=a | ticket=OMN-1 | x"
    for rows in ((named,), (caused,), (bound, owner_claim)):
        (found,) = tracker_items(rows, table.open_rows, _stamp(T0), policy)
        assert found.running_lane == (None if older else "a"), rows
        assert found.state is (EnumItemState.OPEN if older else EnumItemState.OWNED)


@pytest.mark.parametrize("closed", [False, True], ids=["never-closed", "closed"])
def test_item_owner_dispatch_tracker_next_step_claim_counts_as_live_until_past_a_lane_life(
    closed: bool,
) -> None:
    """The owner pass and the reading drop a dead claim; a closed claim of any age still handed its item on."""
    item = item_fold.item_id_for(
        EnumItemSource.BLOCKED_LANE, "2026-11-19T11:00:00Z fix-a-1000"
    )
    rows = [
        BLOCKED,
        "2026-11-19T11:05:00Z | CLAIM | lane=next-a | ticket=OMN-500 | actor=x | model=x | "
        f"cause={POLICY.cause_prefix}:{item}",
    ]
    if closed:
        rows.append(
            "2026-11-19T11:30:00Z | TERMINAL | lane=next-a | ticket=OMN-500 | outcome=done | "
            "friction=none | finished"
        )
    ledger = InMemoryLedger(tuple(rows))
    clock = Clock(T0 + timedelta(hours=POLICY.claim_live_hours))
    reading = HandlerUnownedReading(
        live_rows=partial(live_claim_rows, policy=POLICY),
        overlay=OVERLAY,
        rows=ledger,
        plan_owner=InMemoryPlanOwner(),
        appender=None,
        clock=clock,
    ).read(dry_run=True)
    result = _handler(ledger, clock, ClaimingPlacer(ledger, clock)).handle(
        ModelItemOwnerRequest(run_id="r", dry_run=True)
    )
    assert [(i.state, i.running_lane) for i in result.items] == [
        (EnumItemState.DONE if closed else EnumItemState.OPEN, None)
    ]
    assert reading.verdict is (
        EnumReadingVerdict.OK if closed else EnumReadingVerdict.FINDING
    )
