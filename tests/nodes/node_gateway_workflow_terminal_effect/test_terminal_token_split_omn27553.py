# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Completed terminal carries prompt_tokens and completion_tokens (OMN-27553).

A completed terminal payload may carry integer ``prompt_tokens`` and ``completion_tokens``.
The handler must propagate them into the ``ModelTerminalUpdate``. When absent, both are
``None``. A bool or negative value for either field is malformed and dead-lettered,
mirroring the existing ``total_tokens`` validation.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
    load_contract_routes,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_applied import (
    EnumGatewayTerminalOutcome as Outcome,
)
from tests.nodes.node_gateway_workflow_terminal_effect.fakes import (
    FakeDeadLetter,
    FakeRow,
    FakeTerminalStore,
)

_ROUTES, _ = load_contract_routes()
_FAILED = next(t for t, s in _ROUTES.items() if s == "failed")
_COMPLETED = next(t for t, s in _ROUTES.items() if s == "completed")
_TENANT = uuid4()
_CORR = uuid4()


def _completed_terminal(**overrides: Any) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "topic": _COMPLETED,
        "correlation_id": str(_CORR),
        "tenant_id": str(_TENANT),
        "workflow_id": None,
        "status": "completed",
        "failure_class": None,
        "failure_code": None,
        "retryable": False,
        "failure_reason": None,
        "origin_topic": "onex.cmd.omnibase-infra.delegation-request.v1",
        "model_used": "claude-sonnet-4-20250514",
        "total_tokens": 1500,
        "latency_ms": 250,
    }
    wire.update(overrides)
    return wire


def _make(
    rows: list[FakeRow] | None = None,
) -> tuple[HandlerGatewayWorkflowTerminal, FakeTerminalStore, FakeDeadLetter]:
    store = FakeTerminalStore(rows if rows is not None else [FakeRow(_TENANT, _CORR)])
    dlq = FakeDeadLetter()
    return HandlerGatewayWorkflowTerminal(store, dlq), store, dlq


async def test_completed_terminal_with_token_counts_propagates_them_omn27553() -> None:
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=800, completion_tokens=700),
        )
    )
    assert result.outcome is Outcome.APPLIED
    row = store.rows[0]
    assert row.status == "completed"
    assert row.columns["prompt_tokens"] == 800
    assert row.columns["completion_tokens"] == 700
    assert dlq.records == []


async def test_completed_terminal_without_token_counts_yields_none_omn27553() -> None:
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(),
        )
    )
    assert result.outcome is Outcome.APPLIED
    row = store.rows[0]
    assert row.status == "completed"
    assert row.columns["prompt_tokens"] is None
    assert row.columns["completion_tokens"] is None
    assert dlq.records == []


async def test_completed_terminal_with_bool_prompt_tokens_is_dead_lettered_omn27553() -> (
    None
):
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=True, completion_tokens=700),
        )
    )
    assert result.outcome is Outcome.DEAD_LETTERED
    assert store.rows[0].status == "published"
    assert len(dlq.records) == 1


async def test_completed_terminal_with_bool_completion_tokens_is_dead_lettered_omn27553() -> (
    None
):
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=800, completion_tokens=False),
        )
    )
    assert result.outcome is Outcome.DEAD_LETTERED
    assert store.rows[0].status == "published"
    assert len(dlq.records) == 1


async def test_completed_terminal_with_negative_prompt_tokens_is_dead_lettered_omn27553() -> (
    None
):
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=-1, completion_tokens=700),
        )
    )
    assert result.outcome is Outcome.DEAD_LETTERED
    assert store.rows[0].status == "published"
    assert len(dlq.records) == 1


async def test_completed_terminal_with_negative_completion_tokens_is_dead_lettered_omn27553() -> (
    None
):
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=800, completion_tokens=-5),
        )
    )
    assert result.outcome is Outcome.DEAD_LETTERED
    assert store.rows[0].status == "published"
    assert len(dlq.records) == 1


async def test_completed_terminal_with_zero_token_counts_is_valid_omn27553() -> None:
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=0, completion_tokens=0),
        )
    )
    assert result.outcome is Outcome.APPLIED
    row = store.rows[0]
    assert row.columns["prompt_tokens"] == 0
    assert row.columns["completion_tokens"] == 0
    assert dlq.records == []


async def test_completed_terminal_with_only_prompt_tokens_propagates_it_omn27553() -> (
    None
):
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(prompt_tokens=42),
        )
    )
    assert result.outcome is Outcome.APPLIED
    row = store.rows[0]
    assert row.columns["prompt_tokens"] == 42
    assert row.columns["completion_tokens"] is None
    assert dlq.records == []


async def test_completed_terminal_with_only_completion_tokens_propagates_it_omn27553() -> (
    None
):
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(completion_tokens=99),
        )
    )
    assert result.outcome is Outcome.APPLIED
    row = store.rows[0]
    assert row.columns["prompt_tokens"] is None
    assert row.columns["completion_tokens"] == 99
    assert dlq.records == []


async def test_terminal_carries_only_the_door_answering_backend_omn27803() -> None:
    handler, store, dlq = _make()
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(
            topic=_COMPLETED,
            payload=_completed_terminal(answering_backend="customer_local"),
        )
    )
    assert result.outcome is Outcome.APPLIED
    assert store.rows[0].columns["answering_backend"] == "customer_local"

    for other in ({"answering_backend": "byok-openrouter"}, {}):
        handler, store, dlq = _make()
        result = await handler.handle(
            ModelDelegationTerminalEnvelope(
                topic=_COMPLETED, payload=_completed_terminal(**other)
            )
        )
        assert result.outcome is Outcome.APPLIED
        assert store.rows[0].columns["answering_backend"] is None
        assert dlq.records == []
