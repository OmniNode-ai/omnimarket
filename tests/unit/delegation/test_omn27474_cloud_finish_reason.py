# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC39: a cloud run records why the provider stopped.

MEASURED CAUSE (cloud dev, 2026-12-22T15:41Z). Run c9feea41-83ad-4344-8a87-fa2d247cbe0a
(an OpenRouter model, own key) reached the decisions snapshot with
``finish_reason = "absent"``, while a local run reads ``stop``. The cloud model-call step
(``HandlerInferenceIntent``) reads the provider's ``finish_reason`` to refuse a truncated
answer, then builds its response without it; the workflow's attempt takes the reason from the
gate verdict, and the bus gate is told none, so every cloud attempt recorded ABSENT.

The response model is omnibase_core's. ``_NextCoreResponse`` below is that model with the
one optional field the core change added, and ``_OlderCoreResponse`` is the model without
it, so ``test_an_older_core_*`` pins the guard that keeps the field off such a core,
whichever core is pinned.

Failure modes, written before the change:
  F1 the model-call step drops the provider's finish reason.
  F2 a reply with no finish reason is recorded as "stop" (a guess, not a report).
  F3 on an omnibase_core without the field the step raises (extra="forbid") instead of
     sending none.
  F4 the workflow drops the reported reason, so the accepted attempt records ABSENT.
  F5 the reported reason overrides a reason the gate itself was told.
  F6 end to end, the hosted decisions row still reads "absent" for a run whose provider
     said "stop".
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
from pydantic import Field, create_model

import omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent as inference_intent
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
    _attempt_finish_reason,
    _record_inference_response,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    _canonical_result_to_task_delegated_payload,
)
from tests.unit.delegation.test_omn18265_provider_error_in_200_body import (
    _bind_transport,
    _intent,
)

_TENANT = "91c74442-1233-4c97-b191-911a10346fdf"
_SERVED = "example-vendor/served-model"


class _NextCoreResponse(ModelInferenceResponseData):
    """The pinned core's response model plus the optional field the core change adds."""

    finish_reason: str | None = Field(default=None, exclude_if=lambda v: v is None)


# The response model as a core without the field declares it, with the same config, so
# passing the field to it raises (extra="forbid").
_OlderCoreResponse: Any = create_model(
    "_OlderCoreResponse",
    __config__=ModelInferenceResponseData.model_config,
    **{
        name: (field.annotation, field)
        for name, field in ModelInferenceResponseData.model_fields.items()
        if name != "finish_reason"
    },
)


def _body(choice_extra: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "gen-omn27474-finish",
        "choices": [{"message": {"content": "OK"}, **choice_extra}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }


def _response(cid: Any, finish_reason: str | None) -> ModelInferenceResponseData:
    return _NextCoreResponse(
        correlation_id=cid,
        content="### ANSWER\nA database index is a lookup structure. It helps on selective reads.",
        model_used=_SERVED,
        llm_call_id="gen-omn27474-finish",
        latency_ms=6479,
        prompt_tokens=306,
        completion_tokens=209,
        total_tokens=515,
        finish_reason=finish_reason,
    )


def _gate(cid: Any, finish_reason: EnumProviderFinishReason) -> ModelQualityGateResult:
    return ModelQualityGateResult(
        correlation_id=cid,
        passed=True,
        quality_score=1.0,
        failure_reasons=(),
        fallback_recommended=False,
        finish_reason=finish_reason,
    )


# -- the model-call step ---------------------------------------------------------


@pytest.mark.unit
def test_the_step_carries_the_finish_reason_the_provider_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1."""
    monkeypatch.setattr(
        inference_intent, "ModelInferenceResponseData", _NextCoreResponse
    )
    _bind_transport(monkeypatch, _body({"finish_reason": "stop"}))
    response = inference_intent.HandlerInferenceIntent().handle(_intent())
    assert response.content == "OK"
    assert response.model_dump(mode="json")["finish_reason"] == "stop"


@pytest.mark.unit
def test_a_reply_with_no_finish_reason_records_none_never_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2."""
    monkeypatch.setattr(
        inference_intent, "ModelInferenceResponseData", _NextCoreResponse
    )
    _bind_transport(monkeypatch, _body({}))
    response = inference_intent.HandlerInferenceIntent().handle(_intent())
    assert response.content == "OK"  # control: the call itself succeeded
    assert "finish_reason" not in response.model_dump(mode="json")


@pytest.mark.unit
def test_an_older_core_without_the_field_sends_none_and_does_not_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F3: the guard keeps the field off a response model that does not declare it."""
    monkeypatch.setattr(
        inference_intent, "ModelInferenceResponseData", _OlderCoreResponse
    )
    _bind_transport(monkeypatch, _body({"finish_reason": "stop"}))
    response = inference_intent.HandlerInferenceIntent().handle(_intent())
    assert response.content == "OK"
    assert "finish_reason" not in response.model_dump(mode="json")


# -- the workflow ------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("gate_said", "step_said", "recorded"),
    [
        # F4: the gate was told nothing; the step's report is kept.
        (EnumProviderFinishReason.ABSENT, "stop", EnumProviderFinishReason.STOP),
        # F5: a reason the gate was told wins.
        (EnumProviderFinishReason.LENGTH, "stop", EnumProviderFinishReason.LENGTH),
        # Neither said anything: absent stays absent.
        (EnumProviderFinishReason.ABSENT, None, EnumProviderFinishReason.ABSENT),
    ],
)
def test_the_attempt_records_the_gate_reason_else_the_step_reason(
    gate_said: EnumProviderFinishReason,
    step_said: str | None,
    recorded: EnumProviderFinishReason,
) -> None:
    handler = HandlerDelegationWorkflow()
    cid = uuid4()
    workflow = (
        handler._new_workflow_state_for_test(cid)
        if hasattr(handler, "_new_workflow_state_for_test")
        else None
    )
    from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
        DelegationWorkflowState,
    )

    workflow = workflow or DelegationWorkflowState(correlation_id=cid)
    _record_inference_response(workflow, _response(cid, step_said))
    assert _attempt_finish_reason(_gate(cid, gate_said), workflow) is recorded


# -- end to end: provider reply to the hosted decisions row ----------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_a_cloud_run_whose_provider_said_stop_projects_stop() -> None:
    """F6: request, own-key route, the step's response, gate verdict, terminal, row."""
    handler = HandlerDelegationWorkflow()
    cid = uuid4()
    await handler.handle_async(
        ModelDelegationRequest(
            prompt="In two sentences, explain what a database index is and when it helps.",
            task_type="document",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            tenant_id=_TENANT,
        )
    )
    await handler.handle_async(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="document",
            selected_model=_SERVED,
            model_candidates=(_SERVED,),
            selected_backend_id=uuid5(
                NAMESPACE_DNS, "omninode.ai/backends/byok-openrouter"
            ),
            endpoint_url="https://openrouter.ai/api/v1",
            cost_tier="tenant_overlay",
            max_context_tokens=65536,
            max_tokens=4096,
            system_prompt="You are an assistant.",
            rationale="OMN-27474 cloud finish reason.",
        )
    )
    # Exact-class dispatch, so the next core's response goes straight to its handler.
    handler.handle_inference_response(_response(cid, "stop"))
    output = await handler.handle_async(_gate(cid, EnumProviderFinishReason.ABSENT))
    terminals = [
        e for e in output.events if type(e).__name__ == "ModelDelegationCompleted"
    ]
    assert len(terminals) == 1, [type(e).__name__ for e in output.events]
    row = _canonical_result_to_task_delegated_payload(
        terminals[0].model_dump(mode="json")
    )
    assert row["finish_reason"] == "stop"
