# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One slow verify does not turn the rest of a closer tick into verify_not_run (OMN-25856).

A ticket whose checks were each killed at the per-check ceiling took minutes, and the closer then assumed that
cost for every ticket after it, so 13 to 15 of 20 read verify_not_run per tick. A verifier that honours the
dispatch budget (as the real DoD verifier does) is now handed a fair share of the time left per candidate,
so the slow ticket ends unresolved at its share and the fast tickets behind it still verify.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from omnimarket.models.ticket_closer import (
    EnumCloserAction,
    ModelCloserCandidate,
    ModelCloserVerifyReading,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import clamp_to_budget
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.handler_ticket_closer_scheduled import (
    HandlerTicketCloserScheduled,
)
from tests.nodes.node_ticket_closer_scheduled_effect.clear_guard_facts import (
    CLEAR_GUARD_FACTS,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_golden_chain_ticket_closer import (
    T0,
    Writer,
    schedule,
    tick,
)

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Source:
    def __init__(self, count: int) -> None:
        self.found = [
            ModelCloserCandidate(
                guard_facts=CLEAR_GUARD_FACTS,
                ticket_id=f"OMN-{n}",
                criteria=("AC1",),
                all_prs_merged=True,
            )
            for n in range(1, count + 1)
        ]

    def candidates(self, now: datetime, limit: int) -> list[ModelCloserCandidate]:
        return list(self.found)


class _BudgetedVerifier:
    """A verifier that, like the DoD verifier, never runs past the open dispatch budget."""

    honours_dispatch_budget = True

    def __init__(self, clock: _Clock, costs: dict[str, float]) -> None:
        self.clock = clock
        self.costs = costs
        self.calls: list[str] = []
        self.complete: list[str] = []

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        self.calls.append(ticket_id)
        want = self.costs.get(ticket_id, 2.0)
        spent = clamp_to_budget(want)
        self.clock.now += spent
        if spent >= want:
            self.complete.append(ticket_id)
        # Cut at its share: a partial run still ran, and holds the ticket.
        return ModelCloserVerifyReading(
            ticket_id=ticket_id,
            ran=True,
            total_checks=2,
            verified_count=2 if spent >= want else 1,
            behavior_proving_count=2 if spent >= want else 1,
            bound_criteria=("AC1",) if spent >= want else (),
        )


def _closer(
    count: int, costs: dict[str, float]
) -> tuple[HandlerTicketCloserScheduled, _BudgetedVerifier, _Clock]:
    clock = _Clock()
    verifier = _BudgetedVerifier(clock, costs)
    overlay = schedule().model_copy(
        update={
            "max_candidates_per_run": count,
            "ticket_timeout_seconds": 60,
            "run_interval_seconds": 60,
            "run_budget_seconds": None,
        }
    )
    closer = HandlerTicketCloserScheduled(
        schedule=overlay,
        source=_Source(count),
        verifier=verifier,
        writer=Writer(),
        run_budget_seconds=540.0,
        monotonic=clock,
    )
    return closer, verifier, clock


async def test_one_slow_ticket_does_not_starve_the_tickets_behind_it() -> None:
    """Red before: the 300 s first ticket made the closer assume 300 s for each of the other 19."""
    closer, verifier, clock = _closer(count=20, costs={"OMN-1": 300.0})

    result = await closer.handle(tick(T0))

    assert result is not None
    assert len(verifier.calls) == 20
    assert result.examined == 20
    not_run = [
        o for o in result.outcomes if o.action is EnumCloserAction.VERIFY_NOT_RUN
    ]
    assert not_run == []
    assert clock.now <= 540.0
    assert verifier.complete == [f"OMN-{n}" for n in range(2, 21)]
    assert result.outcomes[0].action is EnumCloserAction.HELD


async def test_the_last_ticket_is_still_started_when_shares_are_spent() -> None:
    """Every ticket costing its whole share leaves the last one a share, never a not-started refusal."""
    closer, verifier, clock = _closer(
        count=20, costs={f"OMN-{n}": 1000.0 for n in range(1, 21)}
    )

    result = await closer.handle(tick(T0))

    assert result is not None
    assert len(verifier.calls) == 20
    assert clock.now <= 540.0
