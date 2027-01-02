# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every delivery handle() claims gets one ending before the claim's deadline (OMN-24903).

The claim store is the real ``DelegationClaimPort`` over the in-memory adapter,
so "the claim is still open" is read with the same ``stalled_claims`` call the
delegation reaper makes.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers import (
    handler_delegate_skill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_handler_execution_budget import (
    ModelDelegationReaperConfig,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    CLAIMS_TABLE,
    DelegationClaimPort,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = pytest.mark.unit

# Execution budget, margin and reaper grace in seconds: the claim's deadline is
# claim time + _EXECUTION + _GRACE.
_EXECUTION = 2
_GRACE = 2
_HANG_BOUND = 15.0
# The product leaves 1% of a claim's time for the ending. On these 4 second claims
# that is 40 ms, which a loaded test host can lose to scheduling, so the dispatch
# gets half here. A real claim lasts at least the reaper's grace.
_TEST_DISPATCH_SHARE = 0.5


class _Claims(DelegationClaimPort):
    """The real claim port, keeping what each ending was written with and when."""

    def __init__(self) -> None:
        self.db = InmemoryDatabaseAdapter()
        super().__init__(database=self.db)
        self.endings: list[tuple[datetime, dict[str, object], bool]] = []
        self.deadline_at: datetime | None = None

    def claim(self, **kwargs: Any) -> Any:
        context = kwargs.get("reap_context")
        if context is not None:
            self.deadline_at = context.deadline_at
        return super().claim(**kwargs)

    def record_terminal(self, **kwargs: Any) -> Any:
        outcome = super().record_terminal(**kwargs)
        self.endings.append((datetime.now(UTC), kwargs["terminal"], outcome.won))
        return outcome


class _RaisingPort:
    """A dispatch that raises the attempts_count=0 validation error."""

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        ModelDelegateSkillFailed(
            status="failed",
            correlation_id=kwargs["correlation_id"],
            task_type=kwargs["task_type"],
            error_message="harness call refused",
            attempts_count=0,
        )
        raise AssertionError("the model must refuse a zero attempt count")


class _ZeroAttemptPort:
    """The measured run 9f2181fd: a harness answer with no attempt and no cause."""

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        return {
            "status": "failed",
            "correlation_id": str(kwargs["correlation_id"]),
            "quality_gate_passed": False,
            "attempts_count": 0,
            "attempts": [],
            "error_message": "harness call refused",
        }


class _StuckCleanupPort:
    """Never answers, and its cancel cleanup never returns either."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = asyncio.Event()

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await self.release.wait()
            self.finished.set()
        raise AssertionError("unreachable")


class _LateAnswerPort(_StuckCleanupPort):
    """Swallows the cancellation and answers for real after the claim ended."""

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await self.release.wait()
        self.finished.set()
        return {
            "status": "completed",
            "content": "a late real answer",
            "model_name": "m",
            "quality_gate_passed": True,
        }


@pytest.fixture(autouse=True)
def _short_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    # raising=False: the unfixed handler has no such name and must fail on behaviour.
    monkeypatch.setattr(
        handler_delegate_skill,
        "_DISPATCH_SHARE_OF_CLAIM",
        _TEST_DISPATCH_SHARE,
        raising=False,
    )
    monkeypatch.setattr(
        handler_delegate_skill,
        "resolve_task_class_execution_budget",
        lambda _task_type: SimpleNamespace(
            task_class_timeout_ceiling_seconds=_EXECUTION,
            terminal_delivery_margin_seconds=_GRACE,
        ),
    )
    monkeypatch.setattr(
        handler_delegate_skill,
        "process_delegation_reaper_config",
        lambda: ModelDelegationReaperConfig(
            grace_seconds=_GRACE, max_reaps_per_tick=25, scan_interval_seconds=1
        ),
    )


def _request() -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="write a test",
        task_type="test",
        source="claude-code",
        correlation_id=uuid4(),
    )


def _envelope(request: ModelDelegateSkillRequest) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope[object](
        envelope_id=uuid4(),
        payload={},
        correlation_id=request.correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
    )


async def _deliver(
    port: object, claims: _Claims, request: ModelDelegateSkillRequest
) -> tuple[object, UUID]:
    handler = handler_delegate_skill.HandlerDelegateSkill(
        dispatch_port=cast(Any, port),
        idempotency_port=claims,
    )
    envelope = _envelope(request)
    with bind_dispatch_envelope(envelope):
        task = asyncio.create_task(handler.handle(request))
    done, _ = await asyncio.wait({task}, timeout=_HANG_BOUND)
    assert done, "handle() never returned, so the claim got no ending"
    return task.result(), envelope.envelope_id


def _assert_one_failed_ending(claims: _Claims, delivery_id: UUID) -> str:
    assert claims.deadline_at is not None
    assert (
        claims.stalled_claims(now=claims.deadline_at + timedelta(seconds=1), limit=10)
        == []
    ), "the claim is still open past its deadline"
    assert len(claims.endings) == 1
    recorded_at, record, won = claims.endings[0]
    assert won
    assert recorded_at < claims.deadline_at
    assert record["cls"] == "ModelDelegateSkillFailed"
    data = record["data"]
    assert isinstance(data, dict)
    assert data["status"] in {"failed", "timeout"}
    assert data["command_id"] == str(delivery_id)
    return str(data["error_message"])


async def test_a_dispatch_raising_the_zero_attempt_error_ends_naming_the_stage() -> (
    None
):
    claims = _Claims()

    terminal, delivery_id = await _deliver(_RaisingPort(), claims, _request())

    assert isinstance(terminal, ModelDelegateSkillFailed)
    message = _assert_one_failed_ending(claims, delivery_id)
    assert "attempts_count (0)" in message
    assert "stage reached: dispatch" in message


async def test_a_raise_while_building_the_terminal_ends_the_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _refused_by_the_model(
        request: ModelDelegateSkillRequest, *_args: Any, **_kwargs: Any
    ) -> object:
        return ModelDelegateSkillFailed(
            status="failed",
            correlation_id=request.correlation_id,
            task_type=request.task_type,
            error_message="harness call refused",
            attempts_count=0,
        )

    monkeypatch.setattr(
        handler_delegate_skill, "_response_from_result", _refused_by_the_model
    )
    claims = _Claims()

    terminal, delivery_id = await _deliver(_ZeroAttemptPort(), claims, _request())

    assert isinstance(terminal, ModelDelegateSkillFailed)
    message = _assert_one_failed_ending(claims, delivery_id)
    assert "stage=terminal_build" in message
    assert "attempts_count (0)" in message
    assert "input_value" not in message


async def test_a_zero_attempt_result_ends_the_claim_as_a_refusal() -> None:
    claims = _Claims()

    terminal, delivery_id = await _deliver(_ZeroAttemptPort(), claims, _request())

    assert isinstance(terminal, ModelDelegateSkillFailed)
    message = _assert_one_failed_ending(claims, delivery_id)
    assert terminal.terminal_failure_cause is (
        EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
    )
    assert message == "harness call refused"


async def test_a_budget_that_cannot_be_read_still_ends_the_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unknown(_task_type: str) -> object:
        raise ValueError("no execution budget for this task class")

    monkeypatch.setattr(
        handler_delegate_skill, "resolve_task_class_execution_budget", _unknown
    )
    claims = _Claims()

    terminal, _ = await _deliver(_ZeroAttemptPort(), claims, _request())

    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert len(claims.endings) == 1
    assert "no execution budget" in (terminal.error_message or "")


async def test_a_cancel_cleanup_that_never_returns_ends_before_the_deadline() -> None:
    claims = _Claims()
    port = _StuckCleanupPort()

    terminal, delivery_id = await _deliver(port, claims, _request())

    assert isinstance(terminal, ModelDelegateSkillFailed)
    assert "stage=terminal_wait" in _assert_one_failed_ending(claims, delivery_id)
    port.release.set()
    await asyncio.wait_for(port.finished.wait(), timeout=5)


async def test_a_late_real_answer_makes_no_second_ending() -> None:
    claims = _Claims()
    port = _LateAnswerPort()

    terminal, delivery_id = await _deliver(port, claims, _request())
    port.release.set()
    await asyncio.wait_for(port.finished.wait(), timeout=5)
    await asyncio.sleep(0.05)

    assert isinstance(terminal, ModelDelegateSkillFailed)
    _assert_one_failed_ending(claims, delivery_id)
    assert not [
        row
        for row in claims.db.query(CLAIMS_TABLE)
        if str(row["delivery_id"]).startswith("late:")
    ]


async def test_shutdown_with_a_cleanup_that_never_returns_still_ends_the_claim() -> (
    None
):
    claims = _Claims()
    port = _StuckCleanupPort()
    handler = handler_delegate_skill.HandlerDelegateSkill(
        dispatch_port=cast(Any, port),
        idempotency_port=claims,
    )
    request = _request()
    envelope = _envelope(request)
    with bind_dispatch_envelope(envelope):
        task = asyncio.create_task(handler.handle(request))
    await asyncio.wait_for(port.started.wait(), timeout=5)
    task.cancel()

    done, _ = await asyncio.wait({task}, timeout=_HANG_BOUND)

    assert done, "handle() never returned after the shutdown cancellation"
    assert "shut down" in _assert_one_failed_ending(claims, envelope.envelope_id)
    port.release.set()
    await asyncio.wait_for(port.finished.wait(), timeout=5)
