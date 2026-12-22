# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closer run returns inside the runtime's dispatch deadline (OMN-26316).

Reserve the writer's full sequence of calls before starting verification.
Adapters without a declared call count still cost one ticket timeout.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.ticket_closer import (
    EnumCloserAction,
    ModelCloserCandidate,
    ModelCloserVerifyReading,
    ModelCloserWriteReceipt,
    ModelTicketCloserScheduleOverlay,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import clamp_to_budget
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.handler_ticket_closer_scheduled import (
    HandlerTicketCloserScheduled,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_done_writer import (
    BusTicketDoneWriter,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_golden_chain_ticket_closer import (
    schedule as fixture_schedule,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_ticket_reader import Call

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)


class _Clock:
    """A monotonic clock each verify call advances by the ticket timeout, the worst case it may take."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Source:
    def __init__(self, found: list[ModelCloserCandidate]) -> None:
        self.found = found

    def candidates(
        self, now: datetime, limit: int
    ) -> list[ModelCloserCandidate] | None:
        return self.found


class _SlowVerifier:
    def __init__(self, clock: _Clock, cost: float, *, bounded: bool = False) -> None:
        self.clock = clock
        self.cost = cost
        self.honours_dispatch_budget = bounded
        self.verified: list[str] = []

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        self.verified.append(ticket_id)
        self.clock.now += clamp_to_budget(self.cost)
        return ModelCloserVerifyReading(ticket_id=ticket_id, ran=False)


class _Writer:
    def mark_done(
        self, ticket_id: str, *, state: str, lane: str, evidence: str
    ) -> ModelCloserWriteReceipt:
        return ModelCloserWriteReceipt(ok=True)


def _schedule(
    max_candidates: int, ticket_timeout: int
) -> ModelTicketCloserScheduleOverlay:
    data = fixture_schedule().model_dump()
    data["max_candidates_per_run"] = max_candidates
    data["ticket_timeout_seconds"] = ticket_timeout
    return ModelTicketCloserScheduleOverlay.model_validate(data)


def _tick() -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=T0,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=T0,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


async def test_a_run_starts_no_candidate_whose_worst_case_ends_past_the_budget() -> (
    None
):
    """Red before OMN-26316: all 20 candidates were verified, 20 x 60s = 1200s of verify alone."""
    clock = _Clock()
    verifier = _SlowVerifier(clock, cost=60.0)
    tickets = [
        ModelCloserCandidate(
            ticket_id=f"OMN-{n}", criteria=("AC1",), all_prs_merged=True
        )
        for n in range(1, 21)
    ]
    handler = HandlerTicketCloserScheduled(
        schedule=_schedule(max_candidates=20, ticket_timeout=60),
        source=_Source(tickets),
        verifier=verifier,
        writer=_Writer(),
        run_budget_seconds=540.0,
        monotonic=clock,
    )

    result = await handler.handle(_tick())

    assert result is not None
    # Each candidate may cost verify + write, 2 x 60s; one starts only while 120s still fits under 540s, so eight start (at 0s to 420s).
    assert verifier.verified == [f"OMN-{n}" for n in range(1, 9)]
    assert clock.now <= 540.0
    assert result.examined == 20
    skipped = result.outcomes[8:]
    assert all(o.action is EnumCloserAction.VERIFY_NOT_RUN for o in skipped)
    assert all("runtime dispatch budget" in o.reason for o in skipped)


async def test_a_run_inside_the_budget_examines_every_candidate() -> None:
    clock = _Clock()
    verifier = _SlowVerifier(clock, cost=1.0)
    tickets = [
        ModelCloserCandidate(
            ticket_id=f"OMN-{n}", criteria=("AC1",), all_prs_merged=True
        )
        for n in range(1, 4)
    ]
    handler = HandlerTicketCloserScheduled(
        schedule=_schedule(max_candidates=3, ticket_timeout=60),
        source=_Source(tickets),
        verifier=verifier,
        writer=_Writer(),
        run_budget_seconds=540.0,
        monotonic=clock,
    )

    result = await handler.handle(_tick())

    assert result is not None
    assert verifier.verified == ["OMN-1", "OMN-2", "OMN-3"]


@pytest.mark.parametrize(
    ("bounded", "budget", "expected_verify_time"),
    [
        (True, 180, 0),
        (True, 181, 1),
        (False, 239, 0),
        (False, 240, 60),
    ],
)
async def test_bus_writer_reserves_comment_transition_and_fresh_read(
    bounded: bool, budget: int, expected_verify_time: int
) -> None:
    """A budget-aware check needs at least one second. Others reserve one full timeout."""
    clock = _Clock()
    verifier = _SlowVerifier(clock, cost=60, bounded=bounded)
    call = Call(state="Done")
    ticket = ModelCloserCandidate(
        ticket_id="OMN-1", criteria=("AC1",), all_prs_merged=True
    )
    handler = HandlerTicketCloserScheduled(
        schedule=_schedule(max_candidates=1, ticket_timeout=60),
        source=_Source([ticket]),
        verifier=verifier,
        writer=BusTicketDoneWriter(call),
        run_budget_seconds=budget,
        monotonic=clock,
    )
    result = await handler.handle(_tick())
    assert result is not None
    assert verifier.verified == (["OMN-1"] if expected_verify_time else [])
    assert clock.now == expected_verify_time
    assert call.requests == []
