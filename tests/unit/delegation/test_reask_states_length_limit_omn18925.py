# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A re-ask after an answer over a length limit states that limit (OMN-18925).

An answer longer than the prompt or the task class allows is refused, and the
same request went out again without saying why. These tests drive a first answer
through the real quality gate and read the second inference intent. The number
stated is the one the gate applied: the prompt's own count, or the contract's
conciseness threshold. A refusal for any other cause states no limit, though the
answer was long.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest

from omnimarket.inference.task_class_authority import resolve_quality_rule
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow,
)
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
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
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


def _marked(answer: str) -> str:
    return f"### ANSWER\n{answer}"


async def _added_by_each_reask(
    prompt: str,
    refused_contents: Sequence[str],
    heuristic: tuple[str, ...] = _HEURISTIC,
    restate: Callable[[ModelQualityGateResult], ModelQualityGateResult] = lambda v: v,
) -> list[str]:
    """The text each later ask carries beyond the first one."""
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
    asks: list[ModelInferenceIntent] = []
    for attempt, content in enumerate((*refused_contents, None)):
        (ask,) = [
            e
            for e in await handler.handle(
                _routing_decision(cid, f"backend-{attempt}", heuristic)
            )
            if isinstance(e, ModelInferenceIntent)
        ]
        asks.append(ask)
        if content is None:
            break
        gate_intent = next(
            e
            for e in await handler.handle(
                ModelInferenceResponseData(
                    correlation_id=cid,
                    content=content,
                    model_used="test-model",
                    latency_ms=50,
                )
            )
            if isinstance(e, ModelQualityGateIntent)
        )
        await handler.handle(restate(HandlerQualityGateIntent().handle(gate_intent)))
    first = asks[0]
    for later in asks[1:]:
        assert later.prompt.startswith(first.prompt)
        assert later.system_prompt == first.system_prompt
    return [later.prompt.removeprefix(first.prompt) for later in asks[1:]]


async def _added_by_reask(
    prompt: str, refused_answer: str, heuristic: tuple[str, ...] = _HEURISTIC
) -> str:
    """The text the second ask carries, after a refused marked answer."""
    (added,) = await _added_by_each_reask(prompt, [_marked(refused_answer)], heuristic)
    return added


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
async def test_reask_states_the_contract_threshold_that_refused_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    resolve_bar = handler_delegation_workflow.resolve_required_bar_authority
    # The scored rule refuses only through the score bar. Beside one other rule
    # its miss leaves 0.8, so the bar is set just above that.
    monkeypatch.setattr(
        handler_delegation_workflow,
        "resolve_required_bar_authority",
        lambda **kwargs: replace(resolve_bar(**kwargs), required_bar=0.85),
    )
    added = await _added_by_reask(
        _SOURCE,
        _long_answer(rule.threshold // 10),
        ("concise", "semantic_adequacy"),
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


@pytest.mark.asyncio
async def test_reask_after_a_missing_answer_marker_states_no_limit() -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    # Over the class threshold, and refused only for the missing marker.
    (added,) = await _added_by_each_reask(_SOURCE, [_long_answer(rule.threshold // 10)])

    assert added == ""


@pytest.mark.asyncio
async def test_reask_after_an_answer_no_rule_can_accept_states_no_limit() -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    # Neither rule can promote an answer, so it is refused for that.
    added = await _added_by_reask(
        _SOURCE, _long_answer(rule.threshold // 10), ("no_refusal", "concise")
    )

    assert added == ""


@pytest.mark.asyncio
async def test_reask_after_a_low_score_states_no_limit_the_answer_kept() -> None:
    (added,) = await _added_by_each_reask(
        _SOURCE,
        [_marked(_SENTENCE)],
        ("concise", "semantic_adequacy"),
        restate=lambda verdict: verdict.model_copy(update={"quality_score": 0.5}),
    )

    assert added == ""


@pytest.mark.asyncio
async def test_third_ask_drops_the_limit_after_another_refusal() -> None:
    second, third = await _added_by_each_reask(
        f"{_SOURCE} Use at most 17 words.",
        [_marked(_long_answer(4)), _marked(_REFUSAL)],
    )

    assert "at most 17 words" in second
    # The rule's own text stays for the rest of the run; the number does not.
    assert "at most 17 words" not in third
    assert not any(character.isdigit() for character in third)
