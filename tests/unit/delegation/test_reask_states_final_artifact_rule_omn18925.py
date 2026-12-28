# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A re-ask after a ``final_artifact_only`` refusal states that rule (OMN-18925).

A code answer with text outside its code block is refused, and the same request
went out again without saying why. These tests drive a first answer through the
real quality gate and read the second inference intent. The rule is stated to
the model; no word of the refused answer travels with it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_intent import (
    ModelInferenceIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_quality_gate_intent import (
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

pytestmark = pytest.mark.unit

_RULE_PHRASE = "outside the code block"

_PROSE_AROUND_CODE = (
    "Certainly, zebraquartz walkthrough follows.\n\n"
    "```python\ndef vermilionharbor() -> int:\n    return 1\n```\n\n"
    "Lastly, obsidianmeadow commentary."
)
# Refused for its code alone: nothing sits outside the block.
_BROKEN_CODE_ONLY = "```python\ndef vermilionharbor( -> int:\n```"


def _routing_decision(cid: UUID, backend: str) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=cid,
        task_type="code_generation",
        selected_model="test-model",
        selected_backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{backend}"),
        endpoint_url="http://test-llm.invalid:8000/v1/chat/completions",
        cost_tier="low",
        tier_name="local",
        max_context_tokens=65536,
        max_tokens=4096,
        system_prompt="You are a code generation assistant.",
        rationale="test",
        dod_deterministic=("compiles_without_errors", "final_artifact_only"),
    )


async def _first_and_second_intent(
    refused_answer: str,
) -> tuple[ModelInferenceIntent, ModelInferenceIntent]:
    cid = uuid4()
    handler = HandlerDelegationWorkflow()
    await handler.handle(
        ModelDelegationRequest(
            prompt="Write a function that returns one.",
            task_type="code_generation",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    (first,) = [
        e
        for e in await handler.handle(_routing_decision(cid, "first"))
        if isinstance(e, ModelInferenceIntent)
    ]
    gate_intent = next(
        e
        for e in await handler.handle(
            ModelInferenceResponseData(
                correlation_id=cid,
                content=refused_answer,
                model_used="test-model",
                latency_ms=50,
            )
        )
        if isinstance(e, ModelQualityGateIntent)
    )
    verdict = HandlerQualityGateIntent().handle(gate_intent)
    assert not verdict.passed
    await handler.handle(verdict)
    (second,) = [
        e
        for e in await handler.handle(_routing_decision(cid, "second"))
        if isinstance(e, ModelInferenceIntent)
    ]
    return first, second


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def _outbound(intent: ModelInferenceIntent) -> str:
    return f"{intent.system_prompt}\n{intent.prompt}"


@pytest.mark.asyncio
async def test_reask_states_the_rule_and_carries_no_refused_text() -> None:
    first, second = await _first_and_second_intent(_PROSE_AROUND_CODE)

    assert _RULE_PHRASE not in _outbound(first)
    assert _RULE_PHRASE in second.prompt
    # The re-ask is the first ask plus one block of rule text.
    assert second.prompt.startswith(first.prompt)
    assert second.system_prompt == first.system_prompt
    added = second.prompt.removeprefix(first.prompt)
    for marker in ("zebraquartz", "vermilionharbor", "obsidianmeadow"):
        assert marker not in _outbound(second)
    assert _words(added).isdisjoint(
        {"certainly", "walkthrough", "follows", "lastly", "commentary", "def"}
    )


@pytest.mark.asyncio
async def test_reask_after_another_rule_does_not_state_it() -> None:
    first, second = await _first_and_second_intent(_BROKEN_CODE_ONLY)

    assert _RULE_PHRASE not in _outbound(second)
    assert second.prompt == first.prompt
