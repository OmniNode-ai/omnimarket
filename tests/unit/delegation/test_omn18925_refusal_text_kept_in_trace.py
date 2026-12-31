# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: a provider refusal keeps the provider's words in the delegation trace.

A 404, a billing refusal and an account refusal are told to the caller in the plain
line that onex writes. The provider's own words, without any key, are kept beside
it on the attempt record and on the provider call step of the run trace.

Planted fault: the provider's text carries values shaped like secrets, and none of
them may appear anywhere after the call step.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import httpx
import pytest
from omnibase_core.models.delegation.wire import (
    ModelInferenceIntent,
    ModelInferenceResponseData,
)
from pydantic import BaseModel

from omnimarket.enums.enum_run_step_kind import EnumRunStepKind
from omnimarket.models.routing.model_escalation_decision_result import (
    ModelEscalationDecisionResult,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.run_steps import (
    run_steps_for_terminal,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as call_step,
)
from omnimarket.nodes.node_projection_live_events.handlers.handler_runtime_writer import (
    LiveEventsProjectionWriter,
)
from omnimarket.nodes.node_projection_live_events.handlers.live_events_text import (
    without_text,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "vendor/model-under-test:free"
TENANT = "a0ea038d-8538-494c-b004-4ceaf9677fac"

# Made of parts so that no line here looks like a real key.
SENT_KEY = "acme.customer." + "41f7c2d9e0"
SHAPED_KEY = "sk" + "-" + "PlantedValue" * 3
BEARER = "Planted" + "BearerToken123456"
PLANTED = (SENT_KEY, SHAPED_KEY, BEARER)

PROVIDER_WORDS = "No endpoints found that support this request"
BODY = json.dumps(
    {
        "error": {
            "message": (
                f"{PROVIDER_WORDS}. key {SENT_KEY} other {SHAPED_KEY} "
                f"sent as Bearer {BEARER}"
            ),
            "code": 404,
        }
    }
)


def _intent(cid: UUID) -> ModelInferenceIntent:
    return ModelInferenceIntent(
        base_url=URL,
        model=MODEL,
        system_prompt="You are a helpful assistant.",
        prompt="Say hello.",
        max_tokens=64,
        temperature=0.0,
        timeout_seconds=30.0,
        correlation_id=cid,
    )


def _through_the_call_step(
    cid: UUID, status: int, body: str
) -> ModelInferenceResponseData:
    client = MagicMock()
    client.return_value.__enter__.return_value.post.return_value = httpx.Response(
        status, text=body, request=httpx.Request("POST", URL)
    )
    with (
        patch.object(httpx, "Client", client),
        patch.object(call_step, "_resolve_api_key", return_value=SENT_KEY),
    ):
        return call_step.HandlerInferenceIntent().handle(_intent(cid))


def _no_further_rung(*_: object, **__: object) -> ModelEscalationDecisionResult:
    return ModelEscalationDecisionResult(
        can_escalate=False, terminal_failure_reason="fixture_no_higher_tier"
    )


def _finish(
    monkeypatch: pytest.MonkeyPatch, cid: UUID, response: ModelInferenceResponseData
) -> tuple[HandlerDelegationWorkflow, list[BaseModel]]:
    handler = HandlerDelegationWorkflow()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Say hello.",
            task_type="test",
            correlation_id=cid,
            tenant_id=TENANT,
            emitted_at=datetime.now(UTC),
        )
    )
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="test",
            selected_model=MODEL,
            selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/cheap"),
            endpoint_url=URL,
            cost_tier="low",
            max_context_tokens=65536,
            max_tokens=1024,
            system_prompt="You are a helpful assistant.",
            rationale="fixture",
            tier_name="claude",
        )
    )
    monkeypatch.setattr(handler, "_maybe_retry_sibling_backend", lambda *_a, **_k: None)
    monkeypatch.setattr(handler, "_decide_escalation", _no_further_rung)
    return handler, list(handler.handle_inference_response(response))


@pytest.mark.parametrize(
    ("status", "label"),
    [
        (404, "PROVIDER_MODEL_NOT_FOUND"),
        (402, "PROVIDER_BILLING"),
        (403, "PROVIDER_ACCOUNT_REFUSED"),
    ],
)
def test_the_trace_keeps_the_providers_words_without_any_key(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: int,
    label: str,
) -> None:
    cid = uuid4()
    with caplog.at_level(logging.DEBUG):
        response = _through_the_call_step(cid, status, BODY)
        handler, events = _finish(monkeypatch, cid, response)

    attempt = handler._workflows[cid].escalation_history[-1]
    assert attempt.provider_error_text is not None
    assert PROVIDER_WORDS in attempt.provider_error_text
    # The reason that is shown stays the plain line.
    assert label in attempt.failure_reasons[0]
    assert PROVIDER_WORDS not in " ".join(attempt.failure_reasons)

    steps = run_steps_for_terminal(
        events, handler=handler, correlation_id=cid, tenant_id=TENANT
    )
    (call,) = [s for s in steps if s.step_kind is EnumRunStepKind.PROVIDER_CALL]
    assert call.reason is not None
    assert label in call.reason
    assert PROVIDER_WORDS in call.reason

    everything = "\n".join(
        [response.error_message, caplog.text]
        + [e.model_dump_json() for e in events]
        + [s.model_dump_json() for s in steps]
    )
    for secret in PLANTED:
        assert secret not in everything
    assert PROVIDER_WORDS not in caplog.text
    # The platform-wide live feed stores neither the terminal's copy nor the step's.
    writer = LiveEventsProjectionWriter.__new__(LiveEventsProjectionWriter)
    stored = [
        without_text(writer.event_payload(e.model_dump(mode="json")))
        for e in [*events, *steps]
    ]
    assert PROVIDER_WORDS not in json.dumps(stored)


def test_a_failure_that_already_carries_the_body_has_no_second_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = uuid4()
    response = _through_the_call_step(cid, 500, BODY)
    handler, _ = _finish(monkeypatch, cid, response)

    assert PROVIDER_WORDS in response.error_message
    attempt = handler._workflows[cid].escalation_history[-1]
    assert attempt.provider_error_text is None
    assert "provider_error_text" not in attempt.model_dump()
    for secret in PLANTED:
        assert secret not in response.error_message


def test_the_platform_wide_live_feed_does_not_store_the_providers_words() -> None:
    step = {"reason": f"PROVIDER_BILLING (HTTP 402) | provider said: {PROVIDER_WORDS}"}

    stored = LiveEventsProjectionWriter.event_payload(MagicMock(), dict(step))

    assert stored == {"reason": "PROVIDER_BILLING (HTTP 402)"}
