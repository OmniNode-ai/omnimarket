# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Piece 15: the hourly synthetic delegated task returns a result and a cost, and dropping the result flips the reading (OMN-22977).

The task goes through the REAL delegation orchestrator on the in-memory bus (the same handler
the chain tests drive). Its terminal event is judged by node_delegation_synthetic_probe_compute,
which renders the ledger row the piece 15 reading selects, and node_reading_compute reads those
rows over closed hourly windows exactly as the reading writer does. Nothing in the path is a
double except the in-memory bus.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import EllipsisType
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.config.settings import get_settings
from omnimarket.models.delegation_bus_probe import decode_probe_issued_at
from omnimarket.models.model_reading import (
    EnumCellOp,
    EnumReadingVerdict,
    EnumSourceMode,
    ModelCellPredicate,
    ModelLedgerEvidenceRow,
    ModelPieceReadingSpec,
    ModelReadingComputeRequest,
    ModelReadingComputeResult,
    ModelReadingSource,
    ModelReadingSourceRows,
)
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.handlers.handler_delegation_bus_probe_judge import (
    HandlerDelegationBusProbeJudge,
)
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.models import (
    ModelBoardProbeResult,
    ModelDelegationBusProbeTerminal,
)
from omnimarket.nodes.node_delegation_bus_probe_trigger_effect.handlers.handler_delegation_bus_probe_trigger import (
    HandlerDelegationBusProbeTrigger,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_synthetic_probe_compute.handlers.handler_delegation_synthetic_probe import (
    HandlerDelegationSyntheticProbe,
)
from omnimarket.nodes.node_delegation_synthetic_probe_compute.models.model_delegation_synthetic_probe import (
    EnumSyntheticProbeReason,
    EnumSyntheticProbeVerdict,
    ModelSyntheticProbeRequest,
    ModelSyntheticProbeResult,
)
from omnimarket.nodes.node_projection_board_probe_results.handlers.board_probe_results_fold import (
    HandlerProjectionBoardProbeResults,
)
from omnimarket.nodes.node_projection_board_probe_results.models import (
    EnumBoardProbeOutcome,
    ModelBoardProbeResultPayload,
)
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    HandlerReadingCompute,
)
from tests.chains.delegation import _builders as b
from tests.chains.delegation.conftest import pinned_bifrost_contract

__all__ = ["pinned_bifrost_contract"]

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("pinned_bifrost_contract", "stub_provider_quota_reader"),
]

PROBE = HandlerDelegationSyntheticProbe()
RULES = PROBE.rules
READING = HandlerReadingCompute()
HOUR = timedelta(seconds=RULES.cadence_seconds)
T0 = datetime(2026, 11, 7, 9, 0, tzinfo=UTC)
# The writer reads a closed window a short while after it ends.
CLOSE_DELAY = timedelta(seconds=60)

SPEC = ModelPieceReadingSpec(
    piece=RULES.row_piece,
    name="delegation-chain",
    readable_today=True,
    basis="synthetic-hourly-task",
    sources=(
        ModelReadingSource(
            source_id="synthetic-task",
            row_type="STATUS",
            lane=RULES.row_lane,
            cells={"src": RULES.row_source, "piece": str(RULES.row_piece)},
            mode=EnumSourceMode.COUNT,
            pass_when=(
                ModelCellPredicate(cell="verdict", op=EnumCellOp.EQ, value="PASS"),
            ),
            min_rows=1,
            # The bound of the reading is the cadence: one task per hour must pass in the window.
            max_age_seconds=RULES.cadence_seconds,
        ),
    ),
    injected_fault="Drop the result of the synthetic task in a test route",
)


async def run_synthetic_task(
    *,
    drop_result: bool = False,
    answer: str = "pong",
    terminal_cost: float | None = None,
) -> tuple[UUID, tuple[b.ChainEvent, ...]]:
    """Drive the synthetic task through the real orchestrator to its terminal events."""

    def issue(h: b.HandlerDelegationWorkflow, c: UUID) -> list:
        return h.handle_delegation_request(
            ModelDelegationRequest(
                prompt=RULES.prompt,
                task_type="test",
                correlation_id=c,
                emitted_at=datetime.now(UTC),
                tenant_id=b.TENANT,
            )
        )

    def infer(h: b.HandlerDelegationWorkflow, c: UUID) -> list:
        response = b.inference_ok(c).model_copy(
            update={"content": "### ANSWER\n" + answer}
        )
        return h.handle_inference_response(response)

    cid, run = await b.drive(
        [
            issue,
            lambda h, c: h.handle_routing_decision(
                b.routing_decision(c, tier_name="free_local")
            ),
            infer,
            lambda h, c: h.handle_gate_result(b.gate_result(c, passed=True)),
        ]
    )
    terminal = next(
        e for e in run.events if type(e.payload).__name__ == "ModelDelegationCompleted"
    )
    # The test route: the terminal as the synthetic task's observer saw it, with the result
    # and the cost it carried. The drop is injected here, on the observed terminal.
    payload = terminal.payload
    assert isinstance(payload.content, str)
    content = "" if drop_result else payload.content
    update: dict[str, Any] = {"content": content}
    if terminal_cost is not None:
        update["cumulative_attempt_cost"] = terminal_cost
    observed = terminal.__class__(
        topic=terminal.topic,
        event_type=terminal.event_type,
        correlation_id=terminal.correlation_id,
        causation_id=terminal.causation_id,
        payload=payload.model_copy(update=update),
    )
    events = tuple(observed if e is terminal else e for e in run.events)
    return cid, events


# The in-memory terminal carries no timestamps: the observation time is simulated, not measured.
SIMULATED_ELAPSED = timedelta(seconds=12)


def judge(
    cid: UUID,
    events: tuple[b.ChainEvent, ...],
    *,
    issued_at: datetime,
    elapsed: timedelta = SIMULATED_ELAPSED,
    cost: float | None | EllipsisType = ...,
    probe: HandlerDelegationSyntheticProbe = PROBE,
) -> ModelSyntheticProbeResult:
    terminal = next(
        (e for e in events if type(e.payload).__name__ == "ModelDelegationCompleted"),
        None,
    )
    # The cost is the terminal's own; only an explicit override (including None) replaces it.
    judged_cost = (
        (None if terminal is None else terminal.payload.cumulative_attempt_cost)
        if cost is ...
        else cost
    )
    return probe.handle(
        ModelSyntheticProbeRequest(
            correlation_id=str(cid),
            task_id=f"synthetic-{cid.hex[:12]}",
            issued_at=issued_at,
            observed_at=None if terminal is None else issued_at + elapsed,
            terminal_event_type=None if terminal is None else terminal.event_type,
            result_text=None if terminal is None else terminal.payload.content,
            cost_usd=judged_cost,
        )
    )


def as_row(result: ModelSyntheticProbeResult) -> ModelLedgerEvidenceRow:
    return ModelLedgerEvidenceRow(
        stamp=result.row_stamp,
        row_type="STATUS",
        lane=RULES.row_lane,
        cells={**result.row_cells, "req": str(uuid4())},
        raw=result.row_text,
    )


def read_window(
    rows: list[ModelLedgerEvidenceRow], end: datetime
) -> EnumReadingVerdict:
    return read_window_result(rows, end).verdict


def read_window_result(
    rows: list[ModelLedgerEvidenceRow], end: datetime
) -> ModelReadingComputeResult:
    return READING.handle(
        ModelReadingComputeRequest(
            spec=SPEC,
            window_start=end - HOUR,
            window_end=end,
            cutoff=end + CLOSE_DELAY,
            order_hash="o",
            overlay_hash="v",
            revision="1.0.0",
            sources=(
                ModelReadingSourceRows(source_id="synthetic-task", rows=tuple(rows)),
            ),
        )
    )


def assert_flipped_at_the_task_bound(
    row: ModelLedgerEvidenceRow, issued_at: datetime
) -> None:
    """The window that closes at the task's bound holds the failing row and reads NOT WORKING."""
    deadline = issued_at + timedelta(seconds=RULES.bound_seconds)
    result = read_window_result([row], deadline)
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    # The row itself failed the source: the window was not merely empty.
    assert result.reasons == (
        f"below-minimum:synthetic-task:0-of-{SPEC.sources[0].min_rows}",
    )


async def test_the_synthetic_task_returns_a_result_and_a_cost() -> None:
    cid, events = await run_synthetic_task()
    result = judge(cid, events, issued_at=T0 + timedelta(minutes=5))
    assert result.verdict is EnumSyntheticProbeVerdict.PASS
    assert result.reason is EnumSyntheticProbeReason.OK
    terminal = next(e for e in events if e.event_type == "ModelDelegationCompleted")
    assert result.cost_usd == terminal.payload.cumulative_attempt_cost
    assert result.row_cells["result"] == "present"
    assert result.row_cells["cost_usd"] == f"{result.cost_usd:.6f}"
    assert result.row_cells["elapsed_s"] == str(int(SIMULATED_ELAPSED.total_seconds()))
    assert [e.event_type for e in events][-2:] == [
        "ModelDelegationCompleted",
        "ModelDelegationTerminalCompletedV2",
    ]


async def test_one_passing_task_per_hour_reads_working_window_after_window() -> None:
    rows: list[ModelLedgerEvidenceRow] = []
    for hour in range(3):
        cid, events = await run_synthetic_task()
        rows.append(
            as_row(
                judge(cid, events, issued_at=T0 + hour * HOUR + timedelta(minutes=5))
            )
        )
        assert read_window(rows, T0 + (hour + 1) * HOUR) is EnumReadingVerdict.WORKING


async def test_drop_result_flips_the_reading_within_one_tick_of_its_bound() -> None:
    # Hour 0 passes; hour 1 issues the same task through the same route with its result dropped.
    good_cid, good_events = await run_synthetic_task()
    good = as_row(judge(good_cid, good_events, issued_at=T0 + timedelta(minutes=5)))
    assert read_window([good], T0 + HOUR) is EnumReadingVerdict.WORKING

    dropped_cid, dropped_events = await run_synthetic_task(drop_result=True)
    dropped_result = judge(
        dropped_cid, dropped_events, issued_at=T0 + HOUR + timedelta(minutes=5)
    )
    assert dropped_result.verdict is EnumSyntheticProbeVerdict.FAIL
    assert dropped_result.reason is EnumSyntheticProbeReason.RESULT_DROPPED
    assert dropped_result.row_cells["result"] == "dropped"
    rows = [good, as_row(dropped_result)]
    # The very next closed window reads NOT WORKING, the one tick after the drop.
    assert read_window(rows, T0 + 2 * HOUR) is EnumReadingVerdict.NOT_WORKING
    # The window before the drop is untouched: the reading flipped because of the drop.
    assert read_window(rows, T0 + HOUR) is EnumReadingVerdict.WORKING
    # And it flips by the task's own bound, not only at the next hourly window.
    assert_flipped_at_the_task_bound(rows[-1], T0 + HOUR + timedelta(minutes=5))


async def test_a_passing_task_reads_working_at_the_same_task_bound() -> None:
    """Control: the deadline window is not NOT WORKING for every row, only for a failing one."""
    cid, events = await run_synthetic_task()
    issued_at = T0 + HOUR + timedelta(minutes=5)
    row = as_row(judge(cid, events, issued_at=issued_at))
    deadline = issued_at + timedelta(seconds=RULES.bound_seconds)
    assert read_window([row], deadline) is EnumReadingVerdict.WORKING


async def test_drop_result_flips_the_reading_when_no_terminal_comes_back() -> None:
    cid, events = await run_synthetic_task()
    no_terminal = tuple(e for e in events if e.event_type != "ModelDelegationCompleted")
    result = judge(cid, no_terminal, issued_at=T0 + timedelta(minutes=5))
    assert result.reason is EnumSyntheticProbeReason.NO_TERMINAL
    assert read_window([as_row(result)], T0 + HOUR) is EnumReadingVerdict.NOT_WORKING
    # With no terminal the row is stamped at issue, so the bound is the deadline here too.
    assert_flipped_at_the_task_bound(as_row(result), T0 + timedelta(minutes=5))


async def test_drop_result_flips_the_reading_when_the_probe_row_is_never_written() -> (
    None
):
    cid, events = await run_synthetic_task()
    good = as_row(judge(cid, events, issued_at=T0 + timedelta(minutes=5)))
    assert read_window([good], T0 + HOUR) is EnumReadingVerdict.WORKING
    # No row in the next hour at all: the stale source reads NOT WORKING, never silence.
    assert read_window([good], T0 + 2 * HOUR) is EnumReadingVerdict.NOT_WORKING


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"elapsed": timedelta(seconds=RULES.bound_seconds + 1)}, "over_bound"),
        ({"cost": None}, "cost_missing"),
    ],
)
async def test_each_other_way_to_fail_has_its_own_reason(
    kwargs: dict[str, Any], reason: str
) -> None:
    cid, events = await run_synthetic_task()
    result = judge(cid, events, issued_at=T0, **kwargs)
    assert result.verdict is EnumSyntheticProbeVerdict.FAIL
    assert result.reason.value == reason
    assert read_window([as_row(result)], T0 + HOUR) is EnumReadingVerdict.NOT_WORKING


async def test_a_wrong_answer_fails_with_its_own_reason() -> None:
    cid, events = await run_synthetic_task(answer="something else")
    result = judge(cid, events, issued_at=T0)
    assert result.reason is EnumSyntheticProbeReason.WRONG_ANSWER


async def test_drop_result_flips_control_a_probe_that_ignores_the_result_does_not_flip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failing control: break the probe on purpose and the flip test above would be red."""

    def ignore_the_result(
        self: HandlerDelegationSyntheticProbe,
        request: ModelSyntheticProbeRequest,
        elapsed: int | None,
    ) -> EnumSyntheticProbeReason:
        return EnumSyntheticProbeReason.OK

    monkeypatch.setattr(HandlerDelegationSyntheticProbe, "_reason", ignore_the_result)
    cid, events = await run_synthetic_task(drop_result=True)
    result = judge(cid, events, issued_at=T0 + timedelta(minutes=5))
    assert result.verdict is EnumSyntheticProbeVerdict.PASS  # the break hides the drop
    assert read_window([as_row(result)], T0 + HOUR) is EnumReadingVerdict.WORKING


async def test_flip_control_a_probe_that_stamps_its_row_at_the_next_tick_misses_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The failing control: a late row stamp leaves the bound window without the failing row."""
    handle = HandlerDelegationSyntheticProbe.handle

    def stamp_at_next_tick(
        self: HandlerDelegationSyntheticProbe, request: ModelSyntheticProbeRequest
    ) -> ModelSyntheticProbeResult:
        result = handle(self, request)
        return result.model_copy(update={"row_stamp": request.issued_at + HOUR})

    monkeypatch.setattr(HandlerDelegationSyntheticProbe, "handle", stamp_at_next_tick)
    issued_at = T0 + HOUR + timedelta(minutes=5)
    cid, events = await run_synthetic_task(drop_result=True)
    row = as_row(judge(cid, events, issued_at=issued_at))
    with pytest.raises(AssertionError):
        assert_flipped_at_the_task_bound(row, issued_at)


async def test_the_whole_flow_request_to_result_cost_row_and_reading() -> None:
    """One whole-flow run: request, routing, inference, gate, terminal, probe row, reading."""
    cid, events = await run_synthetic_task()
    assert [e.event_type for e in events] == [
        "ModelRoutingIntent",
        "ModelInferenceIntent",
        "ModelQualityGateIntent",
        # OMN-27474 r6 G5: the run's model call, booked into usage by model.
        "ModelUsageCallEvent",
        "ModelDelegationCompleted",
        "ModelDelegationTerminalCompletedV2",
    ]
    assert {str(e.correlation_id) for e in events} == {str(cid)}
    result = judge(cid, events, issued_at=T0 + timedelta(minutes=5))
    assert result.verdict is EnumSyntheticProbeVerdict.PASS
    assert read_window([as_row(result)], T0 + HOUR) is EnumReadingVerdict.WORKING


@pytest.mark.parametrize("terminal_cost", [0.0731, 0.0])
async def test_the_judged_cost_is_the_cost_the_terminal_carried(
    terminal_cost: float,
) -> None:
    cid, events = await run_synthetic_task(terminal_cost=terminal_cost)
    terminal = next(e for e in events if e.event_type == "ModelDelegationCompleted")
    assert terminal.payload.cumulative_attempt_cost == terminal_cost
    result = judge(cid, events, issued_at=T0)
    assert result.verdict is EnumSyntheticProbeVerdict.PASS
    assert result.cost_usd == terminal_cost
    assert result.row_cells["cost_usd"] == f"{terminal_cost:.6f}"


async def test_the_cost_of_the_run_the_orchestrator_produced_is_judged_unchanged() -> (
    None
):
    cid, events = await run_synthetic_task()
    terminal = next(e for e in events if e.event_type == "ModelDelegationCompleted")
    result = judge(cid, events, issued_at=T0)
    assert result.cost_usd == terminal.payload.cumulative_attempt_cost


# The task the runtime really issues: node_delegation_bus_probe_trigger_effect sends it on
# the runtime tick and node_delegation_bus_probe_judge_effect grades the terminal into the
# board probe row. The tests above judge the ledger-row rule; these drive the issued path.

LANE_TENANT = "6a0c1d33-1d0e-4a3f-9c2f-3b7d2f9a1c04"


@pytest.fixture
def lane_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "onex_tenant_id", "")
    monkeypatch.setenv("ONEX_LANE_CHAIN_TENANT_IDS", LANE_TENANT)


def tick(now: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def now_hour() -> datetime:
    # The orchestrator measures a request's age against the wall clock, so the ticks are current.
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


async def run_issued_task(
    request: ModelDelegationRequest,
    monkeypatch: pytest.MonkeyPatch,
    *,
    drop_result: bool = False,
    drop_cost: bool = False,
) -> ModelDelegationBusProbeTerminal:
    """Serve the issued request with the real orchestrator; return what the judge is handed."""
    real_uuid4 = b.uuid4
    ids = iter([request.correlation_id])
    # The chain driver mints its own workflow id; hand it the issued one first.
    monkeypatch.setattr(b, "uuid4", lambda: next(ids, None) or real_uuid4())
    cid, run = await b.drive(
        [
            lambda h, _c: h.handle_delegation_request(request),
            lambda h, c: h.handle_routing_decision(
                b.routing_decision(c, tier_name="free_local")
            ),
            lambda h, c: h.handle_inference_response(
                b.inference_ok(c).model_copy(update={"content": "### ANSWER\npong"})
            ),
            lambda h, c: h.handle_gate_result(b.gate_result(c, passed=True)),
        ]
    )
    monkeypatch.setattr(b, "uuid4", real_uuid4)
    assert cid == request.correlation_id
    completed = [e for e in run.events if e.event_type == "ModelDelegationCompleted"]
    assert completed, [(e.event_type, str(e.payload)[:900]) for e in run.events]
    terminal = completed[0].payload
    body = terminal.model_dump(mode="json")
    # The test route: what the observer of the terminal is handed, with a part dropped.
    if drop_result:
        body["content"] = ""
    if drop_cost:
        del body["cumulative_attempt_cost"]
    return ModelDelegationBusProbeTerminal.model_validate(
        {
            **body,
            "_topic": "onex.evt.omnibase-infra.delegation-completed.v1",
            "_observed_at": decode_probe_issued_at(cid) + SIMULATED_ELAPSED,
        }
    )


def board_reading(
    terminal: ModelDelegationBusProbeTerminal,
) -> tuple[ModelBoardProbeResult, EnumBoardProbeOutcome]:
    result = HandlerDelegationBusProbeJudge().handle(terminal)
    assert result is not None
    payload = ModelBoardProbeResultPayload.model_validate(
        result.model_dump(mode="json")
    )
    return result, HandlerProjectionBoardProbeResults().handle(payload).row.outcome


async def test_the_runtime_issues_a_task_every_hour_and_it_returns_result_and_cost(
    lane_tenant: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    trigger = HandlerDelegationBusProbeTrigger()
    assert trigger.interval_seconds <= RULES.cadence_seconds
    start = now_hour()
    issued: list[ModelDelegationRequest] = []
    for minute in range(120):
        request = trigger.handle(tick(start + timedelta(minutes=minute)))
        if request is not None:
            issued.append(request)
    hours = {decode_probe_issued_at(r.correlation_id).hour for r in issued}
    assert hours == {start.hour, (start + HOUR).hour}
    terminal = await run_issued_task(issued[-1], monkeypatch)
    result, outcome = board_reading(terminal)
    assert outcome is EnumBoardProbeOutcome.PASS
    cost = terminal.payload["cumulative_attempt_cost"]
    assert f"cost_usd={cost:.6f}" in result.evidence_items


@pytest.mark.parametrize(
    ("drop", "reason", "case"),
    [
        ({"drop_result": True}, "result-dropped", 1),
        ({"drop_cost": True}, "cost-missing", 2),
    ],
)
async def test_drop_result_flips_the_board_reading_of_the_issued_task(
    lane_tenant: None,
    monkeypatch: pytest.MonkeyPatch,
    drop: dict[str, bool],
    reason: str,
    case: int,
) -> None:
    # A short interval: the orchestrator refuses a request emitted long before it is served.
    trigger = HandlerDelegationBusProbeTrigger(interval_seconds=5)
    # A probe id is made from its issue second, so each case issues at its own seconds.
    start = datetime.now(UTC) - timedelta(seconds=trigger.interval_seconds + case * 10)
    first = trigger.handle(tick(start))
    assert first is not None
    _, before = board_reading(await run_issued_task(first, monkeypatch))
    assert before is EnumBoardProbeOutcome.PASS

    # The next tick that is due sends the task again; this time the route drops a part.
    second = trigger.handle(tick(start + timedelta(seconds=trigger.interval_seconds)))
    assert second is not None
    result, after = board_reading(await run_issued_task(second, monkeypatch, **drop))
    assert after is EnumBoardProbeOutcome.FAIL
    assert result.reasons == [reason]
    # Read on the terminal itself, inside the bound of the task that was dropped.
    assert (
        result.finished_at - decode_probe_issued_at(second.correlation_id)
    ).total_seconds() <= RULES.bound_seconds
