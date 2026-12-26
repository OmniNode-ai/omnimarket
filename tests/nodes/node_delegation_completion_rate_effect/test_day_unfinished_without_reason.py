# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23108 AC3: the reading carries unfinished_share and failures_without_reason over the day window of the overlay.

The rows are planted so that each of the four numbers can only come out right one way: an unfinished run inside the day but
outside the hour, one older than the day, a synthetic one, a failure with a typed cause and two without one.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.model_delegation_completion_rate import (
    ModelDelegationEventFact,
)
from omnimarket.models.model_reading import EnumReadingVerdict as V
from omnimarket.nodes.node_delegation_completion_rate_effect.adapters.events_source import (
    InMemoryEventSource,
    SshPostgresEventSource,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.handlers.handler_delegation_completion_rate_run import (
    HandlerDelegationCompletionRateRun,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.models.model_delegation_rate_run import (
    ModelDelegationRateRunResult,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_delegation_completion_rate_compute.completion_rate_support import (
    NOW,
    above_bound_hour,
    event,
    overlay,
)
from tests.nodes.node_delegation_completion_rate_effect.rate_run_support import (
    FakeRunner,
    answer,
    command,
    db_row,
    effect_overlay,
)

pytestmark = pytest.mark.unit

DAY = {
    "window_seconds": 86400,
    "unfinished_share_below": 0.02,
    "max_failures_without_reason": 0,
}
HOURS_AGO = 60.0


def failed(
    run_id: str, *, hours_ago: float, cause: str | None, ok: bool | None = False
) -> ModelDelegationEventFact:
    return event(hours_ago * HOURS_AGO, ok=ok, gate=None, backend=None).model_copy(
        update={"correlation_id": run_id, "failure_cause": cause}
    )


def planted() -> tuple[ModelDelegationEventFact, ...]:
    """136 finished runs in the hour, three unfinished ones earlier in the day, and rows that must not count."""
    return (
        *above_bound_hour(),
        failed("with-cause", hours_ago=5, cause="timeout"),
        failed("no-cause", hours_ago=6, cause=None),
        failed("no-ending", hours_ago=7, cause="  ", ok=None),
        failed("older-than-the-day", hours_ago=25, cause=None),
        event(60, ok=False, source="synthetic"),
        event(60, ok=False, shadow=True),
    )


def run(
    events: tuple[ModelDelegationEventFact, ...], **day: Any
) -> ModelDelegationRateRunResult:
    handler = HandlerDelegationCompletionRateRun(
        rate_overlay=overlay(day={**DAY, **day}),
        source=InMemoryEventSource(now=NOW, events=events),
        appender=InMemoryLedger(),
        clock=lambda: NOW,
    )
    return handler.handle(command())


def test_without_reason_the_day_counts_and_names_the_failed_runs() -> None:
    result = run(planted())
    assert result.unfinished_share == pytest.approx(3 / 139)
    assert result.failures_without_reason == 2
    assert result.failures_without_reason_ids == ("no-ending", "no-cause")
    assert (result.r_all, result.failed_rate) == (136, 0.0)
    assert result.verdict is V.NOT_WORKING
    assert [r.split(":")[0] for r in result.reasons] == [
        "unfinished_share-not-below-bound",
        "failures_without_reason-above-bound",
    ]
    assert "unfinished_share=0.0216" in result.row
    assert "failures_without_reason=2 " in result.row


def test_without_reason_the_bounds_are_the_overlays() -> None:
    result = run(planted(), unfinished_share_below=0.5, max_failures_without_reason=2)
    assert result.verdict is V.WORKING
    assert result.reasons == ()


def test_without_reason_a_share_at_the_bound_is_not_below_it() -> None:
    events = (*above_bound_hour()[:49], failed("one", hours_ago=2, cause="timeout"))
    assert (
        run(events, unfinished_share_below=0.02)
        .reasons[-1]
        .startswith("unfinished_share-not-below-bound")
    )


def test_without_reason_an_overlay_with_no_day_section_reports_no_number() -> None:
    handler = HandlerDelegationCompletionRateRun(
        rate_overlay=overlay(),
        source=InMemoryEventSource(now=NOW, events=planted()),
        appender=None,
        clock=lambda: NOW,
    )
    result = handler.handle(command(write=False))
    assert (result.unfinished_share, result.failures_without_reason) == (None, None)
    assert result.failures_without_reason_ids == ()
    assert result.verdict is V.WORKING
    assert "unfinished_share" not in result.row


def test_without_reason_the_ssh_read_asks_for_the_day_and_carries_id_and_cause() -> (
    None
):
    rows = [db_row(), db_row(ok=False, gate=None, run_id="lost-run", cause=None)]
    runner = FakeRunner(answer(rows))
    handler = HandlerDelegationCompletionRateRun(
        rate_overlay=overlay(day=DAY),
        source=SshPostgresEventSource(
            effect_overlay().events_source,
            {"TEST_RUNTIME_SSH_HOST": "user@host.example"},
            runner,
        ),
        appender=None,
        clock=lambda: NOW,
    )
    result = handler.handle(command(write=False))
    ((_, script, _),) = runner.calls
    assert "interval '86400 seconds'" in script
    assert "correlation_id" in script
    assert "terminal_failure_cause" in script
    assert result.failures_without_reason_ids == ("lost-run",)
