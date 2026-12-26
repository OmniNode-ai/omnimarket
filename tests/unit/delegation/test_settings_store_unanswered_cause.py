# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21370 AC4: a run ended by a silent settings store does not blame a provider.

The recorded message is the one a budget read raises when the store does not
answer. It reaches a terminal by three roads: the dispatch port (raised, or
reported in its result), the routing leg's consume boundary, and the inference
leg's error response.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause,
)
from omnibase_core.models.delegation.wire import ModelInferenceResponseData
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
    ModelDelegateSkillFailed,
    resolve_terminal_failure_cause,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

_OVERLAY = "node_delegation_code_budget_compute"
_RECORDED = f"{_OVERLAY}: the settings store did not answer (ConnectionError)"
_STORE = EnumDelegationTerminalFailureCause.SETTINGS_STORE_UNAVAILABLE


def _attempt(error_message: str) -> ModelDelegateSkillAttemptRecord:
    return ModelDelegateSkillAttemptRecord(
        backend_id="local-a",
        model_id="model-a",
        tier="local",
        quality_gate_passed=False,
        error_message=error_message,
    )


@pytest.mark.parametrize(
    "message",
    [
        _RECORDED,
        f"{_OVERLAY}: the declared settings store did not answer; "
        "it could not be built (ConnectionError)",
    ],
)
def test_the_recorded_message_names_the_settings_store(message: str) -> None:
    assert resolve_terminal_failure_cause((), error_message=message) is _STORE
    assert resolve_terminal_failure_cause([_attempt(message)]) is _STORE


def test_another_stores_silence_is_still_a_provider_error() -> None:
    assert (
        resolve_terminal_failure_cause((), error_message="the store did not answer")
        is EnumDelegationTerminalFailureCause.PROVIDER_ERROR
    )


class _Port:
    def __init__(self, outcome: dict[str, object] | BaseException) -> None:
        self._outcome = outcome

    async def dispatch(self, **_: Any) -> dict[str, object]:
        if isinstance(self._outcome, BaseException):
            raise self._outcome
        return dict(self._outcome)


@pytest.mark.parametrize(
    "outcome",
    [
        NodeOverlayStoreUnansweredError(_RECORDED, overlay_id=_OVERLAY),
        {
            "status": "failed",
            "error_message": _RECORDED,
            "attempts": [_attempt(_RECORDED).model_dump(mode="json")],
            "attempts_count": 1,
        },
    ],
    ids=["port-raises", "port-reports-after-an-attempt"],
)
async def test_the_caller_is_told_the_store_did_not_answer(
    outcome: dict[str, object] | BaseException,
) -> None:
    handler = HandlerDelegateSkill(
        dispatch_port=cast(Any, _Port(outcome)),
        idempotency_port=DelegationClaimPort(database=InmemoryDatabaseAdapter()),
    )

    ending = await handler.handle(
        ModelDelegateSkillRequest(
            prompt="write a test",
            task_type="test",
            source="claude-code",
            correlation_id=uuid4(),
        )
    )

    assert isinstance(ending, ModelDelegateSkillFailed)
    assert ending.terminal_failure_cause is _STORE
    assert "settings store did not answer" in ending.error_message


def _accepted_workflow(correlation_id: UUID) -> HandlerDelegationWorkflow:
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Reply with the single word: alive.",
            task_type=cast(Any, "research"),
            correlation_id=correlation_id,
            emitted_at=datetime.now(UTC),
        )
    )
    return handler


def _failed_terminal(events: list[Any]) -> ModelDelegationResult:
    (terminal,) = [e for e in events if isinstance(e, ModelDelegationResult)]
    return terminal


@pytest.mark.parametrize(
    ("failure_class", "failure_reason"),
    [
        ("NodeOverlayStoreUnansweredError", "the reason was withheld"),
        ("RuntimeHostError", _RECORDED),
    ],
    ids=["typed-class", "recorded-words"],
)
def test_the_routing_leg_terminal_names_the_settings_store(
    failure_class: str, failure_reason: str
) -> None:
    correlation_id = uuid4()
    handler = _accepted_workflow(correlation_id)

    events = handler.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=correlation_id,
            failure_class=failure_class,
            failure_code=None,
            retryable=False,
            failure_reason=failure_reason,
            origin_topic=TOPIC_ID_ROUTING_REQUEST,
        )
    )

    assert _failed_terminal(events).terminal_failure_cause is _STORE


def test_the_inference_leg_terminal_names_the_settings_store() -> None:
    correlation_id = uuid4()
    handler = _accepted_workflow(correlation_id)
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=correlation_id,
            task_type="research",
            selected_model="local/routing-test-model",
            selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/local"),
            endpoint_url="http://test-coder:8000",
            cost_tier="low",
            tier_name="free_local",
            max_context_tokens=65536,
            max_tokens=32,
            system_prompt="You are a test assistant.",
            rationale="test route",
        )
    )

    events = handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=correlation_id,
            content="",
            model_used="local/routing-test-model",
            latency_ms=1,
            error_message=_RECORDED,
        )
    )

    assert _failed_terminal(events).terminal_failure_cause is _STORE
