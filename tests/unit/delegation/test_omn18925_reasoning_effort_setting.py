# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: the reasoning effort of one model on one task class is a stored setting.

The settings store's entry scoped to the served model may name the whole
``reasoning`` object. It replaces the one the model's protocol profile names, on
the bus path and on the in-process path, and reaches no other model and no other
task class. With no stored value the profile's own effort is sent.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent
from pydantic import ValidationError

from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.handlers.delegation_thinking_control import apply_class_sampling
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.routing.measured_correct_ceiling import CODE_BUDGET_OVERLAY_ID
from omnimarket.models.model_delegation_code_budget import (
    ModelClassSampling,
    ModelStoredReasoning,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

CLASS = "summarization"
OTHER_CLASS = "document"
MODEL = "vendor/summary-model:free"
OTHER_MODEL = "vendor/other-model:free"
BACKEND = "remote-summary-backend"
URL = "https://openrouter.ai/api/v1/chat/completions"
ANSWER = "The release adds a settings field and keeps the old behaviour without it."

_BASE_OVERLAY = (
    "class_budgets_s:\n"
    "  summarization: 180\n"
    "  document: 180\n"
    "sizing_margin: 1.5\n"
    "round_up_to_s: 60\n"
    "min_completed_samples: 3\n"
    "ceiling_s: 600\n"
    "input_ceilings:\n"
    "  local-coder:\n"
    "    summarization: 65536\n"
    "  local-heavy-reasoning:\n"
    "    summarization: 65536\n"
)

_STORED_NONE = (
    f'class_sampling:\n  "{CLASS}@{MODEL}":\n'
    '    reasoning: {effort: "none", exclude: true}\n'
)


@pytest.fixture
def overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))

    def write(class_sampling: str) -> None:
        path = tmp_path / CODE_BUDGET_OVERLAY_ID / "overlay.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_BASE_OVERLAY + class_sampling, encoding="utf-8")

    write("")
    return write


# ---------------------------------------------------------------------------
# The value over the profile's options
# ---------------------------------------------------------------------------


def test_the_stored_reasoning_object_replaces_the_profile_one() -> None:
    given: dict[str, Any] = {"reasoning": {"effort": "minimal", "exclude": True}}

    options, _ = apply_class_sampling(
        given,
        "p",
        ModelClassSampling(
            reasoning=ModelStoredReasoning(effort="none", exclude=True), top_p=0.5
        ),
    )

    assert options == {"reasoning": {"effort": "none", "exclude": True}, "top_p": 0.5}
    assert given == {"reasoning": {"effort": "minimal", "exclude": True}}


def test_an_entry_with_no_reasoning_leaves_the_profile_one() -> None:
    given: dict[str, Any] = {"reasoning": {"effort": "minimal", "exclude": True}}

    options, _ = apply_class_sampling(given, "p", ModelClassSampling(top_k=20))

    assert options == {"reasoning": {"effort": "minimal", "exclude": True}, "top_k": 20}


@pytest.mark.parametrize(
    "stored", [{"effort": "nonee", "exclude": True}, {"effort": "none"}]
)
def test_a_misspelt_or_partial_reasoning_value_is_refused(
    stored: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ModelClassSampling.model_validate({"reasoning": stored})


# ---------------------------------------------------------------------------
# The bus path
# ---------------------------------------------------------------------------


def _dispatched(task_class: str = CLASS, model: str = MODEL) -> ModelInferenceIntent:
    handler = HandlerDelegationWorkflow()
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Summarize the change.",
            task_type=task_class,
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            max_tokens=8192,
        )
    )
    events = handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type=task_class,
            selected_model=model,
            selected_backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{BACKEND}"),
            selected_backend_ref=BACKEND,
            endpoint_url=URL,
            cost_tier="low",
            max_context_tokens=256000,
            max_tokens=64000,
            system_prompt="You are a summarizer.",
            rationale="fixture",
            tier_name="cheap_frontier",
        )
    )
    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    return intent


def _wire_options(intent: ModelInferenceIntent) -> dict[str, Any]:
    """The options the inference effect sends, which re-reads the profile."""
    _, options = handler_inference_intent._build_messages_and_request_options(intent)
    return options


def test_the_bus_call_carries_the_stored_effort(overlay: Any) -> None:
    overlay(_STORED_NONE)

    options = _wire_options(_dispatched())

    assert options["reasoning"] == {"effort": "none", "exclude": True}


def test_with_no_stored_value_the_bus_call_keeps_the_profile_effort(
    overlay: Any,
) -> None:
    options = _wire_options(_dispatched())

    assert options["reasoning"] == {"effort": "minimal", "exclude": True}


@pytest.mark.parametrize(
    ("task_class", "model"), [(OTHER_CLASS, MODEL), (CLASS, OTHER_MODEL)]
)
def test_the_stored_effort_reaches_no_other_class_or_model(
    overlay: Any, task_class: str, model: str
) -> None:
    overlay(_STORED_NONE)

    options = _wire_options(_dispatched(task_class, model))

    assert options["reasoning"] == {"effort": "minimal", "exclude": True}


# ---------------------------------------------------------------------------
# The in-process path
# ---------------------------------------------------------------------------


class _Answers:
    def __init__(self) -> None:
        self.calls: list[ModelLlmDelegationCallRequest] = []

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.calls.append(request)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=ANSWER,
            finish_reason=EnumProviderFinishReason.STOP,
            tokens_in=11,
            tokens_out=22,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )


@pytest.mark.parametrize(
    ("stored", "effort"), [(_STORED_NONE, "none"), ("", "minimal")]
)
def test_the_in_process_call_follows_the_stored_value(
    overlay: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stored: str,
    effort: str,
) -> None:
    overlay(stored)
    backend = ModelResolvedDelegationBackend(
        backend_id=BACKEND,
        model_id=MODEL,
        endpoint_ref=URL,
        tier="cheap_frontier",
        max_tokens=64000,
        timeout_ms=300000,
    )
    monkeypatch.setattr(
        port_mod, "resolve_delegation_backend", lambda *_a, **_k: backend
    )
    effect = _Answers()
    port = port_mod.LocalDelegationDispatchPort(
        effect_handler=effect,
        effect_process_boundary=False,
        evidence_db_path=tmp_path / "evidence.sqlite",
    )

    asyncio.run(
        port.dispatch(
            prompt="Summarize the change in one paragraph.",
            task_type=CLASS,
            correlation_id=uuid4(),
            max_tokens=None,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=600,
            terminal_delivery_margin_seconds=10,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            backend_id=BACKEND,
        )
    )

    assert effect.calls, "no call reached the effect"
    assert effect.calls[0].provider_request_options["reasoning"] == {
        "effort": effort,
        "exclude": True,
    }
