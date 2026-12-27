# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed terminal event that names a tenant ends only that tenant's run (OMN-28614).

A run is the pair of tenant and correlation id. An event that names a tenant is looked up by
the pair. An event that names none is looked up by the correlation id alone, and ends a run
only while one tenant holds that id.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
    load_contract_routes,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_applied import (
    EnumGatewayTerminalDeadLetterReason as Reason,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_gateway_terminal_applied import (
    EnumGatewayTerminalOutcome as Outcome,
)
from tests.nodes.node_gateway_workflow_terminal_effect.fakes import (
    FakeDeadLetter,
    FakeRow,
    FakeTerminalStore,
)

_FAILED_TOPICS = sorted(
    topic for topic, status in load_contract_routes()[0].items() if status == "failed"
)
_FIRST = uuid4()
_SECOND = uuid4()
_CORR = uuid4()
_BOTH_TOPICS = pytest.mark.parametrize("topic", _FAILED_TOPICS)
_BOTH_DIRECTIONS = pytest.mark.parametrize(
    ("named", "other"),
    [(_FIRST, _SECOND), (_SECOND, _FIRST)],
    ids=["first-named", "second-named"],
)


def _event(topic: str, **overrides: Any) -> ModelDelegationTerminalEnvelope:
    payload: dict[str, Any] = {
        "correlation_id": str(_CORR),
        "status": "failed",
        "failure_class": "publisher_malformed",
        "failure_reason": "task_type: Input should be a declared task class",
    }
    payload.update(overrides)
    return ModelDelegationTerminalEnvelope(topic=topic, payload=payload)


def _make(
    *holders: UUID,
) -> tuple[HandlerGatewayWorkflowTerminal, FakeTerminalStore, FakeDeadLetter]:
    store = FakeTerminalStore([FakeRow(tenant, _CORR) for tenant in holders])
    dead_letter = FakeDeadLetter()
    return HandlerGatewayWorkflowTerminal(store, dead_letter), store, dead_letter


def _statuses(store: FakeTerminalStore) -> dict[UUID, str]:
    return {row.tenant_id: row.status for row in store.rows}


def test_both_failure_topics_are_covered() -> None:
    assert len(_FAILED_TOPICS) == 2


@_BOTH_TOPICS
@_BOTH_DIRECTIONS
async def test_a_named_tenant_ends_its_own_run_and_no_other(
    topic: str, named: UUID, other: UUID
) -> None:
    handler, store, dead_letter = _make(_FIRST, _SECOND)
    result = await handler.handle(_event(topic, tenant_id=str(named)))
    assert result.outcome is Outcome.APPLIED
    assert _statuses(store) == {named: "failed", other: "published"}
    assert dead_letter.records == []


@_BOTH_TOPICS
@_BOTH_DIRECTIONS
async def test_a_named_tenant_without_the_run_ends_nothing(
    topic: str, named: UUID, other: UUID
) -> None:
    handler, store, dead_letter = _make(other)
    result = await handler.handle(_event(topic, tenant_id=str(named)))
    assert result.outcome is Outcome.NOT_A_GATEWAY_WORKFLOW
    assert _statuses(store) == {other: "published"}
    assert dead_letter.records == []


@_BOTH_TOPICS
async def test_an_unreadable_tenant_ends_nothing(topic: str) -> None:
    handler, store, _ = _make(_FIRST)
    result = await handler.handle(_event(topic, tenant_id="not-a-uuid"))
    assert result.dead_letter_reason is Reason.MALFORMED_PAYLOAD
    assert _statuses(store) == {_FIRST: "published"}


@_BOTH_TOPICS
@pytest.mark.parametrize("unnamed", [{}, {"tenant_id": None}], ids=["absent", "null"])
async def test_no_named_tenant_ends_the_run_of_the_one_holder(
    topic: str, unnamed: dict[str, Any]
) -> None:
    handler, store, _ = _make(_FIRST)
    result = await handler.handle(_event(topic, **unnamed))
    assert result.outcome is Outcome.APPLIED
    assert _statuses(store) == {_FIRST: "failed"}


@_BOTH_TOPICS
async def test_no_named_tenant_ends_nothing_when_two_tenants_hold_the_id(
    topic: str,
) -> None:
    handler, store, _ = _make(_FIRST, _SECOND)
    result = await handler.handle(_event(topic))
    assert result.dead_letter_reason is Reason.AMBIGUOUS_CORRELATION
    assert _statuses(store) == {_FIRST: "published", _SECOND: "published"}
