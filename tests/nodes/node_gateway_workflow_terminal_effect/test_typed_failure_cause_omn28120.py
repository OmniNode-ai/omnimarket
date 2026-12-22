# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed row names a class and a code when the terminal names a typed cause (OMN-28120).

The recorded failure: the quality gate refused a customer's answer, the terminal carried
``terminal_failure_cause=quality_gate_refused`` and a prose reason, and the row kept the prose
and no class or code, so the customer's status read had nothing a program can act on.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
    load_contract_routes,
)
from omnimarket.nodes.node_gateway_workflow_terminal_effect.models.model_delegation_terminal_envelope import (
    ModelDelegationTerminalEnvelope,
)
from tests.nodes.node_gateway_workflow_terminal_effect.fakes import (
    FakeDeadLetter,
    FakeRow,
    FakeTerminalStore,
)

_ROUTES, _ = load_contract_routes()
_FAILED = next(t for t, s in _ROUTES.items() if s == "failed")
_PROSE = "score_below_required_bar: actual_score=0.000 required_bar=0.800"


async def _columns(**overrides: Any) -> dict[str, Any]:
    tenant, correlation = uuid4(), uuid4()
    store = FakeTerminalStore([FakeRow(tenant, correlation)])
    payload: dict[str, Any] = {
        "correlation_id": str(correlation),
        "tenant_id": str(tenant),
        "model_used": "routing-test-model",
        "total_tokens": 755,
        "latency_ms": 3628,
        "failure_reason": _PROSE,
        "terminal_failure_reason": "escalation exhausted after one tier",
        **overrides,
    }
    await HandlerGatewayWorkflowTerminal(store, FakeDeadLetter()).handle(
        ModelDelegationTerminalEnvelope(topic=_FAILED, payload=payload)
    )
    assert store.rows[0].status == "failed"
    return dict(store.rows[0].columns)


@pytest.mark.parametrize(
    ("cause", "code"),
    [
        ("quality_gate_refused", "ONEX_DELEGATION_QUALITY_GATE_REFUSED"),
        ("timeout", "ONEX_DELEGATION_TIMEOUT"),
    ],
)
async def test_a_typed_cause_reaches_the_row_as_class_and_code(
    cause: str, code: str
) -> None:
    columns = await _columns(terminal_failure_cause=cause)

    assert columns["failure_class"] == "DelegationTerminalFailure"
    assert columns["failure_code"] == code
    assert columns["failure_reason"] == _PROSE


async def test_a_class_and_code_the_reason_states_win_over_the_cause() -> None:
    columns = await _columns(
        terminal_failure_reason="InferenceTimeoutError: ONEX_LEG_TIMEOUT",
        terminal_failure_cause="timeout",
    )

    assert columns["failure_class"] == "InferenceTimeoutError"
    assert columns["failure_code"] == "ONEX_LEG_TIMEOUT"


@pytest.mark.parametrize("cause", [None, "not_a_cause", 7, ["timeout"]])
async def test_an_unknown_cause_is_never_invented(cause: object) -> None:
    columns = await _columns(terminal_failure_cause=cause)

    assert columns["failure_class"] is None
    assert columns["failure_code"] is None
