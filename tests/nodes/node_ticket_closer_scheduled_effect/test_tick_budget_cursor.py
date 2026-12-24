# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A closer tick stops at its budget and the next tick resumes where it stopped (OMN-25487).

The dev closer tick ran 920 to 1013 s against the runtime's 600 s dispatch deadline: a verify is a local
process whose cost is not the bus timeout the static worst case assumed, and a run that stopped early
re-read the same first tickets on the next tick, so the tail never ran. A run now starts no ticket whose cost,
taken as the slowest ticket it has measured this run, would end past the budget, and the tickets it did not
start come first on the next tick (a cursor over the candidate list, reset once every candidate has had a turn).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from omnimarket.models.ticket_closer import (
    EnumCloserAction,
    ModelCloserCandidate,
    ModelCloserVerifyReading,
)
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


class _Verifier:
    def __init__(self, clock: _Clock, cost: float) -> None:
        self.clock = clock
        self.cost = cost
        self.calls: list[str] = []

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        self.calls.append(ticket_id)
        self.clock.now += self.cost
        return ModelCloserVerifyReading(ticket_id=ticket_id, ran=False, error_code="X")


def _closer(
    count: int, cost: float
) -> tuple[HandlerTicketCloserScheduled, _Verifier, _Clock]:
    clock = _Clock()
    verifier = _Verifier(clock, cost)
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


async def test_a_slow_verify_ends_the_tick_inside_the_budget() -> None:
    """Red before: a 300 s verify under a 120 s static worst case started a second ticket and ended at 600 s."""
    closer, verifier, clock = _closer(count=6, cost=300.0)

    result = await closer.handle(tick(T0))

    assert result is not None
    assert verifier.calls == ["OMN-1"]
    assert clock.now <= 540.0
    assert result.examined == 6
    assert all(o.action is EnumCloserAction.VERIFY_NOT_RUN for o in result.outcomes[1:])


async def test_the_next_tick_resumes_at_the_tickets_the_last_tick_did_not_start() -> (
    None
):
    """Red before: every tick re-read OMN-1 first, so tickets past the budget never ran."""
    closer, verifier, clock = _closer(count=6, cost=300.0)

    await closer.handle(tick(T0))
    clock.now = 0.0
    await closer.handle(tick(T0 + timedelta(minutes=5)))
    clock.now = 0.0
    await closer.handle(tick(T0 + timedelta(minutes=10)))

    assert verifier.calls == ["OMN-1", "OMN-2", "OMN-3"]


async def test_the_cursor_wraps_once_every_ticket_has_had_a_turn() -> None:
    closer, verifier, clock = _closer(count=2, cost=300.0)

    for minute in (0, 5, 10):
        clock.now = 0.0
        await closer.handle(tick(T0 + timedelta(minutes=minute)))

    assert verifier.calls == ["OMN-1", "OMN-2", "OMN-1"]


async def test_a_fast_run_examines_every_ticket_and_starts_the_cycle_over() -> None:
    closer, verifier, clock = _closer(count=3, cost=1.0)

    result = await closer.handle(tick(T0))

    assert result is not None
    assert verifier.calls == ["OMN-1", "OMN-2", "OMN-3"]
    clock.now = 0.0
    await closer.handle(tick(T0 + timedelta(minutes=5)))
    assert verifier.calls[3:] == ["OMN-1", "OMN-2", "OMN-3"]
