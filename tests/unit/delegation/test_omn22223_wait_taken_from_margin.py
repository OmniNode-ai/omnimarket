# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22223 AC3: the pick-up wait is taken from the spare margin before the run.

A caller who named a time limit waits that limit plus the delivery margin from
publish. Only the declared grace is needed to carry the terminal back, so the
rest of the margin is time the caller is still waiting. The measured pick-up
wait is taken from that spare part first and only then from the run.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.cli.cli_delegate import _terminal_wait_seconds

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)

pytestmark = pytest.mark.unit

CEILING = 240
MARGIN = 60
GRACE = 15


class _Port:
    """Records the execution time handed over, then ends the run at once."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0
        self.execution_timeout_seconds: int | None = None

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        self.calls += 1
        self.execution_timeout_seconds = kwargs["execution_timeout_seconds"]
        raise self.error


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    queue_wait_seconds: float,
    requested: int | None,
    grace: int | None = GRACE,
    error: Exception | None = None,
) -> tuple[Any, _Port, list[float], int]:
    """Drive one request; return terminal, port, handler waits and caller wait."""
    budget = SimpleNamespace(
        task_class_timeout_ceiling_seconds=CEILING,
        terminal_delivery_margin_seconds=MARGIN,
        requested_timeout_grace_seconds=grace,
    )
    monkeypatch.setattr(
        handler_delegate_skill, "resolve_task_class_execution_budget", lambda _t: budget
    )
    timeouts: list[float] = []
    real = asyncio.wait_for
    owner = asyncio.current_task()

    async def spy(awaitable: Any, timeout: float | None) -> Any:
        if asyncio.current_task() is owner:
            assert timeout is not None
            timeouts.append(timeout)
        return await real(awaitable, timeout)

    monkeypatch.setattr(asyncio, "wait_for", spy)
    port = _Port(error or RuntimeError("stub run: nothing to dispatch"))
    terminal = await HandlerDelegateSkill(dispatch_port=port).handle(
        ModelDelegateSkillRequest(
            prompt="summarise the log",
            task_type="document",
            source="claude-code",
            correlation_id=uuid4(),
            published_at=datetime.now(UTC) - timedelta(seconds=queue_wait_seconds),
            requested_timeout_seconds=requested,
        )
    )
    caller_wait = _terminal_wait_seconds(
        requested_timeout_seconds=requested, execution_budget=budget
    )
    return terminal, port, timeouts, caller_wait


@pytest.mark.asyncio
async def test_a_25_s_wait_leaves_the_whole_named_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, port, timeouts, caller_wait = await _run(
        monkeypatch, queue_wait_seconds=25, requested=180
    )

    assert port.execution_timeout_seconds == 180
    assert timeouts == [pytest.approx(180 + GRACE, abs=0.01)]
    assert 25 + timeouts[0] <= caller_wait


@pytest.mark.asyncio
async def test_only_the_wait_beyond_the_spare_margin_shortens_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spare margin is 60 - 15 = 45 s, so a 75 s wait costs the run 30 s."""
    _, port, timeouts, caller_wait = await _run(
        monkeypatch, queue_wait_seconds=75, requested=180
    )

    assert port.execution_timeout_seconds == pytest.approx(150, abs=1)
    assert timeouts == [pytest.approx(150 + GRACE, abs=2)]
    assert 75 + timeouts[0] <= caller_wait + 0.01


@pytest.mark.asyncio
async def test_a_wait_past_the_named_time_still_runs_while_the_caller_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, port, timeouts, caller_wait = await _run(
        monkeypatch, queue_wait_seconds=120, requested=100
    )

    assert port.calls == 1
    assert port.execution_timeout_seconds == pytest.approx(25, abs=1)
    assert 120 + timeouts[0] <= caller_wait + 0.01


@pytest.mark.asyncio
async def test_a_wait_that_used_up_the_time_is_refused_in_plain_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminal, port, timeouts, _ = await _run(
        monkeypatch, queue_wait_seconds=146.2, requested=100
    )

    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert port.calls == 0
    assert timeouts == []
    message = terminal.error_message or ""
    assert message.startswith("queue_budget_exhausted: queue_wait_ms=146")
    assert "the service is full" in message
    assert "waited 146 s" in message
    assert "a new try will wait about as long" in message
    assert "do not resend it" in message


@pytest.mark.parametrize(
    ("requested", "grace"), [(None, GRACE), (None, None), (180, None)]
)
@pytest.mark.asyncio
async def test_without_a_named_limit_and_grace_the_whole_wait_comes_off_the_run(
    monkeypatch: pytest.MonkeyPatch, requested: int | None, grace: int | None
) -> None:
    _, port, _, _ = await _run(
        monkeypatch, queue_wait_seconds=25, requested=requested, grace=grace
    )

    window = CEILING if requested is None else requested
    assert port.execution_timeout_seconds == pytest.approx(window - 25, abs=1)


@pytest.mark.asyncio
async def test_the_timeout_text_says_what_the_margin_took_and_what_the_run_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    terminal, _, _, _ = await _run(
        monkeypatch,
        queue_wait_seconds=75,
        requested=180,
        error=TimeoutError(),
    )

    message = terminal.error_message or ""
    assert "45000 ms taken from the delivery margin" in message
    assert "30" in message.split("taken from the delivery margin")[1]
    assert "ms deducted from the run" in message
