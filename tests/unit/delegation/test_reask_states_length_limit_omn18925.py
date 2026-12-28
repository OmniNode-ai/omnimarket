# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A re-ask after an answer over a length limit states that limit (OMN-18925).

An answer longer than the prompt or the task class allows is refused, and the
same request went out again without saying why. These tests drive a first answer
through the real quality gate and read the second inference intent. The number
stated is the one the gate applied: the prompt's own count, or the contract's
conciseness threshold.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.inference.task_class_authority import resolve_quality_rule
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

_SOURCE = (
    "Summarize the following note. The harbor crew repainted the north pier "
    "on Monday, replaced two bollards and logged the work before noon."
)
_SENTENCE = "The harbor crew repainted the north pier and replaced two bollards."
# Refused by the no-refusal rule, and short: no length limit is broken.
_REFUSAL = "I cannot help with that request."


def _long_answer(sentences: int) -> str:
    return " ".join([_SENTENCE] * sentences)


# Summarization's length rules beside its no-refusal and adequacy rules.
_HEURISTIC = (
    "no_refusal",
    "concise",
    "within_sentence_limit",
    "within_word_limit",
    "semantic_adequacy",
)


def _routing_decision(
    cid: UUID, backend: str, heuristic: tuple[str, ...] = _HEURISTIC
) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=cid,
        task_type="summarization",
        selected_model="test-model",
        selected_backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{backend}"),
        endpoint_url="http://test-llm.invalid:8000/v1/chat/completions",
        cost_tier="low",
        tier_name="local",
        max_context_tokens=65536,
        max_tokens=4096,
        system_prompt="You are a summarization assistant.",
        rationale="test",
        dod_deterministic=("response_non_empty",),
        dod_heuristic=heuristic,
    )


async def _added_by_reask(
    prompt: str, refused_answer: str, heuristic: tuple[str, ...] = _HEURISTIC
) -> str:
    """The text the second ask carries beyond the first one."""
    cid = uuid4()
    handler = HandlerDelegationWorkflow()
    await handler.handle(
        ModelDelegationRequest(
            prompt=prompt,
            task_type="summarization",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    (first,) = [
        e
        for e in await handler.handle(_routing_decision(cid, "first", heuristic))
        if isinstance(e, ModelInferenceIntent)
    ]
    gate_intent = next(
        e
        for e in await handler.handle(
            ModelInferenceResponseData(
                correlation_id=cid,
                content=f"### ANSWER\n{refused_answer}",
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
        for e in await handler.handle(_routing_decision(cid, "second", heuristic))
        if isinstance(e, ModelInferenceIntent)
    ]
    assert second.prompt.startswith(first.prompt)
    assert second.system_prompt == first.system_prompt
    return second.prompt.removeprefix(first.prompt)


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [17, 23])
async def test_reask_states_the_prompts_word_limit(limit: int) -> None:
    added = await _added_by_reask(
        f"{_SOURCE} Use at most {limit} words.", _long_answer(4)
    )

    assert f"at most {limit} words" in added
    assert "harbor" not in added


@pytest.mark.asyncio
async def test_reask_states_the_prompts_sentence_limit() -> None:
    added = await _added_by_reask(
        f"{_SOURCE} Answer in at most two sentences.", _long_answer(5)
    )

    assert "at most 2 sentences" in added
    assert "words" not in added


@pytest.mark.asyncio
async def test_reask_states_the_contract_threshold_that_refused_the_answer() -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    # The scored rule decides only when it weighs enough to miss the bar, so it
    # stands here beside one other rule.
    added = await _added_by_reask(
        _SOURCE, _long_answer(rule.threshold // 10), ("no_refusal", "concise")
    )

    assert f"at most {rule.threshold} words" in added


@pytest.mark.asyncio
async def test_reask_keeps_the_prompts_word_limit_over_the_class_threshold() -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    limit = rule.threshold + 50
    added = await _added_by_reask(
        f"{_SOURCE} Use at most {limit} words.", _long_answer(limit // 10)
    )

    assert f"at most {limit} words" in added
    assert f"at most {rule.threshold} words" not in added


@pytest.mark.asyncio
async def test_reask_after_another_refusal_states_no_limit() -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    # Within the prompt's limit and over the class threshold, refused by the
    # no-refusal rule: the class threshold did not decide, so it is not stated.
    added = await _added_by_reask(
        f"{_SOURCE} Use at most {rule.threshold * 2} words.",
        f"{_REFUSAL} {_long_answer(rule.threshold // 10)}",
    )

    assert added == ""


@pytest.mark.asyncio
async def test_reask_after_a_short_refused_answer_states_no_limit() -> None:
    added = await _added_by_reask(f"{_SOURCE} Use at most 40 words.", _REFUSAL)

    assert added == ""
