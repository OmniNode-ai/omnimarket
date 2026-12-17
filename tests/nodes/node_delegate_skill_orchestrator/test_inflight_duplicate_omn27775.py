# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27775: one envelope delivered twice while in flight dispatches once.

The claim used to decide the winner by comparing the claim instant it wrote with
the one the store returned, so two claims that read the same clock tick both
believed they won. A loser that found no answer yet also fell through to
dispatch. Both cases are exercised here through the real handler and the real
claim port on SQLite, with a recording dispatch port; no provider or broker.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
    ProtocolDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_delegation_claim,
)

pytestmark = pytest.mark.unit

_INSTANT = datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC)


class _RecordingPort:
    """Counts dispatches and stays in flight long enough for a duplicate to arrive."""

    def __init__(self) -> None:
        self.dispatches = 0

    async def dispatch(self, **_kwargs: Any) -> dict[str, object]:
        self.dispatches += 1
        await asyncio.sleep(0.05)
        raise RuntimeError("recorded; no provider in this test")


def _clock(monkeypatch: pytest.MonkeyPatch, *, tied: bool) -> None:
    ticks = {"n": 0}

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:  # type: ignore[override]
            if not tied:
                ticks["n"] += 1
            moment = _INSTANT + timedelta(microseconds=ticks["n"])
            return cls.fromtimestamp(moment.timestamp(), tz=tz or UTC)

    monkeypatch.setattr(port_delegation_claim, "datetime", _Clock)


def _delivery(correlation_id: UUID, envelope_id: UUID) -> ModelEventEnvelope[object]:
    return ModelEventEnvelope[object](
        envelope_id=envelope_id,
        payload={},
        correlation_id=correlation_id,
        envelope_timestamp=datetime.now(UTC),
        event_type="omnimarket.delegate-skill",
        source_tool="omn27775-test",
    )


def _request(correlation_id: UUID) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="Write pytest unit tests for normalize_status.",
        task_type="test",
        source="codex",
        correlation_id=correlation_id,
    )


async def _deliver_twice(port: _RecordingPort) -> list[object]:
    handler = HandlerDelegateSkill(
        dispatch_port=_as_port(port),
    )
    correlation_id, envelope_id = uuid4(), uuid4()
    request = _request(correlation_id)
    delivery = _delivery(correlation_id, envelope_id)

    async def one() -> object:
        with bind_dispatch_envelope(delivery):
            return await handler.handle(request)

    return list(await asyncio.gather(one(), one()))


def _as_port(port: _RecordingPort) -> ProtocolDelegationDispatchPort:
    return port  # type: ignore[return-value]


@pytest.mark.parametrize("tied", [True, False], ids=["tied_clock", "distinct_clock"])
async def test_inflight_duplicate_distinct_and_tied_clock(
    monkeypatch: pytest.MonkeyPatch, tied: bool
) -> None:
    _clock(monkeypatch, tied=tied)
    port = _RecordingPort()
    await _deliver_twice(port)
    assert port.dispatches == 1


async def test_inflight_duplicate_tied_clock_records_one_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch, tied=True)
    port = _RecordingPort()
    results = await _deliver_twice(port)
    assert port.dispatches == 1
    # The winner answers; the duplicate publishes nothing.
    assert sum(1 for r in results if r is not None) == 1


async def test_inflight_duplicate_losing_claim_no_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3: a losing claim with no answer yet returns without dispatching."""
    _clock(monkeypatch, tied=False)
    port = _RecordingPort()
    results = await _deliver_twice(port)
    assert port.dispatches == 1
    assert results.count(None) == 1


async def test_losing_claim_no_dispatch_when_no_answer_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch, tied=True)
    claims = port_delegation_claim.resolve_delegation_claim_store()
    delivery_id, correlation_id = uuid4(), uuid4()
    first = claims.claim(delivery_id=delivery_id, correlation_id=correlation_id)
    second = claims.claim(delivery_id=delivery_id, correlation_id=correlation_id)
    assert first.won is True
    assert second.won is False
    assert second.served_terminal is None
