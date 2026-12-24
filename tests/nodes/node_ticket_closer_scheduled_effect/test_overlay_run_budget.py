# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled ticket closer ends a run inside the overlay's budget so the runtime's dispatch deadline never abandons it.

The dev runtime's health read an abandoned ``runtime-tick`` dispatch of this closer (age 734 s against a 600 s
deadline) as degraded, so the container stayed unhealthy after /health answered. A run that examines every candidate
back to back has no bound but the sum of its verifier calls; the overlay's ``run_budget_seconds`` stops the run before
the next candidate once it is spent and reports the rest as deferred. The runtime dispatch budget (a handler argument)
is lifted here so these tests read the overlay budget alone; ``test_run_budget.py`` covers the dispatch budget. The controls: with no budget every candidate is
examined, and a budget the run stays inside defers nothing.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.ticket_closer import (
    ModelCloserCandidate,
    ModelCloserVerifyReading,
    ModelTicketCloserScheduleOverlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.handler_ticket_closer_scheduled import (
    HandlerTicketCloserScheduled,
)
from tests.nodes.node_ticket_closer_scheduled_effect.clear_guard_facts import (
    CLEAR_GUARD_FACTS,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_golden_chain_ticket_closer import (
    T0,
    Source,
    Writer,
    schedule,
    tick,
)

pytestmark = pytest.mark.unit


class _Clock:
    """A monotonic clock that advances ``step`` seconds on every verifier call, as a slow verifier does."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        return self.now


class _SlowVerifier:
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.calls: list[str] = []

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        self.calls.append(ticket_id)
        self.clock.now += self.clock.step
        return ModelCloserVerifyReading(
            ticket_id=ticket_id, ran=False, error_code="SLOW"
        )


def _candidates(count: int) -> list[ModelCloserCandidate]:
    return [
        ModelCloserCandidate(
            guard_facts=CLEAR_GUARD_FACTS,
            ticket_id=f"OMN-{n}",
            criteria=("AC1",),
            all_prs_merged=True,
        )
        for n in range(1, count + 1)
    ]


def _closer(
    budget: float | None, step: float, count: int
) -> tuple[HandlerTicketCloserScheduled, _SlowVerifier]:
    clock = _Clock(step)
    verifier = _SlowVerifier(clock)
    overlay = schedule().model_copy(
        update={"run_budget_seconds": budget, "max_candidates_per_run": count}
    )
    closer = HandlerTicketCloserScheduled(
        schedule=overlay,
        source=Source(_candidates(count)),
        verifier=verifier,
        writer=Writer(),
        run_budget_seconds=1e9,
        monotonic=clock,
    )
    return closer, verifier


async def test_a_spent_budget_stops_the_run_before_the_next_candidate() -> None:
    closer, verifier = _closer(budget=250.0, step=100.0, count=5)

    result = await closer.handle(tick(T0))

    assert result is not None
    assert verifier.calls == ["OMN-1", "OMN-2", "OMN-3"]
    assert result.examined == 3
    assert result.deferred == 2
    assert "deferred=2" in result.status_line


async def test_control_with_no_budget_every_candidate_is_examined() -> None:
    closer, verifier = _closer(budget=None, step=100.0, count=5)

    result = await closer.handle(tick(T0))

    assert result is not None
    assert len(verifier.calls) == 5
    assert result.deferred == 0
    assert "deferred" not in result.status_line


async def test_control_a_budget_the_run_stays_inside_defers_nothing() -> None:
    closer, verifier = _closer(budget=1000.0, step=100.0, count=5)

    result = await closer.handle(tick(T0))

    assert result is not None
    assert len(verifier.calls) == 5
    assert result.deferred == 0


def test_error_a_non_positive_budget_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelTicketCloserScheduleOverlay.model_validate(
            {**schedule().model_dump(), "run_budget_seconds": 0}
        )
