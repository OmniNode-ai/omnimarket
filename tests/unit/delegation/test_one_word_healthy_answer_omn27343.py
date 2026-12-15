# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27343: the C16 healthy delegation (task_type test, the single word "alive") is delivered, not refused.

Recorded C16 artifact 16370767768 ended failed: pre_filter_rejected at score 1.000 with
``ambiguous_unmarked_deliverable``. The routing, extraction and workflow path is exercised here with the
check's own prompt and the recorded answer, so a regression in any of the three reads red.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.delegation.deliverable_extraction import (
    EnumDeliverableExtractionRefusal,
    canonical_deliverable_contract_sha256,
    extract_deliverable,
    resolve_task_class_deliverable_contract,
)
from omnimarket.enums.enum_requested_response_shape import EnumRequestedResponseShape
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    DelegationWorkflowState,
    _extract_effective_deliverable,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_resolution,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

pytestmark = pytest.mark.unit

_FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "c16_healthy_alive_omn27343.json").read_text()
)
_PROMPT: str = _FIXTURE["prompt"]
_TASK_TYPE: str = _FIXTURE["task_type"]
_ANSWER: str = _FIXTURE["recorded_answer"]


def _workflow(content_shape: EnumRequestedResponseShape) -> DelegationWorkflowState:
    cid = uuid4()
    contract = resolve_task_class_deliverable_contract(_TASK_TYPE, None)
    workflow = DelegationWorkflowState(correlation_id=cid)
    workflow.effective_deliverable_contract = contract
    workflow.response_contract_sha256 = canonical_deliverable_contract_sha256(contract)
    workflow.routing_decision = ModelRoutingDecision(
        correlation_id=cid,
        task_type=_TASK_TYPE,
        selected_model="model-local",
        selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/local"),
        endpoint_url="https://api.example/v1/chat/completions",
        cost_tier="low",
        tier_name="local",
        max_context_tokens=65536,
        max_tokens=65536,
        system_prompt="You are a writing assistant.",
        rationale="Routed via tier 'local'.",
        requested_shape=content_shape,
    )
    return workflow


def _response(cid: UUID, content: str) -> ModelInferenceResponseData:
    return ModelInferenceResponseData(
        correlation_id=cid,
        content=content,
        model_used="model-local",
        llm_call_id="chatcmpl-omn27343",
        latency_ms=10,
        prompt_tokens=5,
        completion_tokens=1,
        total_tokens=6,
    )


def test_one_word_healthy_answer_delivery_routing_declares_single_word() -> None:
    resolution = resolve_task_class_dod_resolution(_TASK_TYPE, _PROMPT)
    assert resolution.requested_shape is EnumRequestedResponseShape.SINGLE_WORD


@pytest.mark.parametrize("raw", [_ANSWER, f"{_ANSWER}\n", f"  {_ANSWER}  ", "alive."])
def test_one_word_healthy_answer_delivery_extracts_the_bare_word(raw: str) -> None:
    shape = resolve_task_class_dod_resolution(_TASK_TYPE, _PROMPT).requested_shape
    contract = resolve_task_class_deliverable_contract(_TASK_TYPE, None)
    extracted = extract_deliverable(raw, contract, requested_shape=shape)
    assert extracted.refusal is None
    assert extracted.deliverable == raw.strip()


def test_one_word_healthy_answer_delivery_through_the_workflow() -> None:
    shape = resolve_task_class_dod_resolution(_TASK_TYPE, _PROMPT).requested_shape
    workflow = _workflow(shape)
    located, refusal, evidence = _extract_effective_deliverable(
        workflow, _response(workflow.correlation_id, _ANSWER)
    )
    assert refusal is None
    assert located.content == _ANSWER
    assert evidence is not None
    assert evidence.deliverable_chars == len(_ANSWER)


def test_one_word_healthy_answer_delivery_known_bad_without_the_declared_shape() -> (
    None
):
    """Positive control: the refusal the artifact recorded is what an undeclared shape still gets."""
    workflow = _workflow(EnumRequestedResponseShape.UNCONSTRAINED)
    located, refusal, _ = _extract_effective_deliverable(
        workflow, _response(workflow.correlation_id, _ANSWER)
    )
    assert refusal is not None
    assert located.content == ""


@pytest.mark.parametrize(
    "raw",
    [
        "I will think about this.\n\nThe word is alive.\n\nalive",
        "alive\n\nThat is the word you asked for.",
        "alive and well",
    ],
)
def test_ambiguous_unmarked_deliverable_multiparagraph_is_still_refused(
    raw: str,
) -> None:
    shape = resolve_task_class_dod_resolution(_TASK_TYPE, _PROMPT).requested_shape
    contract = resolve_task_class_deliverable_contract(_TASK_TYPE, None)
    extracted = extract_deliverable(raw, contract, requested_shape=shape)
    assert extracted.refusal is EnumDeliverableExtractionRefusal.AMBIGUOUS_UNMARKED
    assert extracted.deliverable == ""
