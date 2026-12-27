# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run the orchestrator refused before dispatch closes its gateway row failed (OMN-18925).

The delegate-skill orchestrator answers such a run on its own failure topic and publishes no
delegation terminal, because no delegation was started. The writer applied only the engine's
``publisher_malformed`` refusal from that topic, so the row stayed ``published`` for ever. The
payload below is the shape of the record read from a lab bus, with the fields the writer never
reads left out.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.nodes.node_gateway_workflow_terminal_effect.handlers.handler_gateway_workflow_terminal import (
    HandlerGatewayWorkflowTerminal,
    HandlerGatewayWorkflowTerminalRefusal,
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

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_SKILL = yaml.safe_load(
    (_NODES / "node_delegate_skill_orchestrator" / "contract.yaml").read_text("utf-8")
)
_SKILL_FAILED = _SKILL["runtime_dispatch"]["terminal_events"]["failure"]
_DELEGATION_FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
_TENANT = uuid4()
_CORR = uuid4()
_MESSAGE = (
    "probe_not_admitted: reason=check_ran_within_minimum_interval; a probe request "
    "runs once per check per minimum interval, so no rung was run"
)


def _answer(**overrides: Any) -> dict[str, Any]:
    wire: dict[str, Any] = {
        "status": "failed",
        "correlation_id": str(_CORR),
        "tenant_id": str(_TENANT),
        "terminal_failure_cause": "refused_before_dispatch",
        "terminal_failure_reason": None,
        "error_message": _MESSAGE,
        "attempts_count": 0,
        "attempts": [],
        "model_name": "",
        "provider": "",
    }
    wire.update(overrides)
    return wire


async def _deliver(
    topic: str, payload: dict[str, Any]
) -> tuple[Outcome, FakeTerminalStore, FakeDeadLetter]:
    store = FakeTerminalStore([FakeRow(_TENANT, _CORR)])
    dlq = FakeDeadLetter()
    handler = HandlerGatewayWorkflowTerminal(store, dlq)
    result = await handler.handle(
        ModelDelegationTerminalEnvelope(topic=topic, payload=payload)
    )
    return result.outcome, store, dlq


async def test_a_run_refused_before_dispatch_closes_the_row_failed() -> None:
    outcome, store, dlq = await _deliver(_SKILL_FAILED, _answer())

    row = store.rows[0]
    assert outcome is Outcome.APPLIED
    assert row.status == "failed"
    assert dlq.records == []
    assert row.columns["failure_reason"] == _MESSAGE
    assert row.columns["failure_class"] == "DelegationRefusedError"
    assert row.columns["failure_code"] == "ONEX_DELEGATION_REFUSED_BEFORE_DISPATCH"


async def test_the_route_bound_handler_closes_only_that_tenants_row() -> None:
    """The runtime hands the route's handler the flat wire dict, which names no topic."""
    other_tenant = FakeRow(uuid4(), _CORR)
    own = FakeRow(_TENANT, _CORR)
    handler = HandlerGatewayWorkflowTerminalRefusal(
        FakeTerminalStore([other_tenant, own]), FakeDeadLetter()
    )

    result = await handler.handle(
        ModelDelegationTerminalEnvelope.model_validate(_answer())
    )

    assert result.outcome is Outcome.APPLIED
    assert own.status == "failed"
    assert other_tenant.status == "published"


@pytest.mark.parametrize(
    "other",
    [
        {"terminal_failure_cause": "provider_error"},
        {"terminal_failure_cause": None},
        {"status": "completed"},
        {"model_used": "some-model"},
    ],
    ids=["a-delegation-ran", "no-cause", "not-failed", "names-a-model"],
)
async def test_another_answer_of_the_orchestrator_is_left_alone(
    other: dict[str, Any],
) -> None:
    outcome, store, dlq = await _deliver(_SKILL_FAILED, _answer(**other))

    assert outcome is Outcome.NOT_A_GATEWAY_WORKFLOW
    assert store.rows[0].status == "published"
    assert dlq.records == []


async def test_a_delegation_terminal_with_that_cause_keeps_the_full_check() -> None:
    """Only the skill failure route takes the short form; a delegation terminal names its model."""
    outcome, store, _ = await _deliver(_DELEGATION_FAILED, _answer())

    assert outcome is Outcome.DEAD_LETTERED
    assert store.rows[0].status == "published"
