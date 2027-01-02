# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A re-ask after a declared rule refusal states that rule (OMN-18925).

A code answer with text outside its code block, an answer over the sentence or
word limit its prompt states, and a test without the unit marker are refused,
and the same request went out again without saying why. These tests drive a
first answer through the real quality gate and read the second inference
intent. The rule is stated to the model; no word of the refused answer travels
with it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
import yaml

import omnimarket.nodes.node_delegation_orchestrator as orchestrator_node
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationFailed,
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
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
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


_SENTENCE = "Zebraquartz crews repainted the vermilionharbor pier before noon."
_ANSWER_MARKERS = ("zebraquartz", "vermilionharbor")
_UNMARKED_TEST = (
    "```python\n"
    "def test_vermilionharbor_zebraquartz() -> None:\n"
    "    assert 1 + 1 == 2\n"
    "```"
)


@dataclass(frozen=True)
class _RuleCase:
    rule: str
    task_type: str
    prompt: str
    refused_answer: str
    deterministic: tuple[str, ...]
    heuristic: tuple[str, ...]
    phrase: str
    # What AC41 states beside the rule: the limit and the refused count.
    numbers: tuple[str, ...] = ()


def _summary_case(
    rule: str, limit: str, phrase: str, numbers: tuple[str, ...]
) -> _RuleCase:
    return _RuleCase(
        rule=rule,
        task_type="summarization",
        prompt=f"Summarize the harbor report in at most {limit}.",
        refused_answer="### ANSWER\n" + " ".join([_SENTENCE] * 3),
        deterministic=("response_non_empty",),
        heuristic=("no_refusal", rule, "semantic_adequacy"),
        phrase=phrase,
        numbers=numbers,
    )


_RULE_CASES = (
    _summary_case(
        "within_sentence_limit",
        "2 sentences",
        "sentence limit",
        (
            "Keep the whole answer to at most 2 sentences.",
            "The refused answer had 3 sentences.",
        ),
    ),
    _summary_case(
        "within_word_limit",
        "12 words",
        "word limit",
        (
            "Keep the whole answer to at most 12 words.",
            "The refused answer had 24 words.",
        ),
    ),
    _RuleCase(
        rule="uses_pytest_mark_unit",
        task_type="test",
        prompt="Write a pytest test for addition. Mark it with @pytest.mark.unit.",
        refused_answer=_UNMARKED_TEST,
        deterministic=(
            "compiles_without_errors",
            "final_artifact_only",
            "uses_pytest_mark_unit",
        ),
        heuristic=("no_refusal",),
        phrase="pytest.mark.unit",
    ),
)


def _declared_directive(rule: str) -> str:
    contract = Path(orchestrator_node.__file__).parent / "contract.yaml"
    declared = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return str(declared["reask_directives"][rule])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _RULE_CASES, ids=lambda case: case.rule)
async def test_reask_states_each_declared_rule(case: _RuleCase) -> None:
    cid = uuid4()
    handler = HandlerDelegationWorkflow()
    await handler.handle(
        ModelDelegationRequest(
            prompt=case.prompt,
            task_type=case.task_type,
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )

    def decision(backend: str) -> ModelRoutingDecision:
        return _routing_decision(cid, backend).model_copy(
            update={
                "task_type": case.task_type,
                "dod_deterministic": case.deterministic,
                "dod_heuristic": case.heuristic,
            }
        )

    (first,) = [
        e
        for e in await handler.handle(decision("first"))
        if isinstance(e, ModelInferenceIntent)
    ]
    gate_intent = next(
        e
        for e in await handler.handle(
            ModelInferenceResponseData(
                correlation_id=cid,
                content=case.refused_answer,
                model_used="test-model",
                latency_ms=50,
            )
        )
        if isinstance(e, ModelQualityGateIntent)
    )
    verdict = HandlerQualityGateIntent().handle(gate_intent)
    assert not verdict.passed
    assert [
        e.rule
        for e in verdict.rule_evaluations
        if not e.passed and e.enforcement == "blocking"
    ] == [case.rule]
    await handler.handle(verdict)

    (attempt,) = handler._workflows[cid].escalation_history
    assert case.rule in attempt.deterministic_failure_rules

    (second,) = [
        e
        for e in await handler.handle(decision("second"))
        if isinstance(e, ModelInferenceIntent)
    ]
    assert second.prompt.startswith(first.prompt)
    assert second.system_prompt == first.system_prompt
    added = second.prompt.removeprefix(first.prompt)
    assert case.phrase in added
    # Contract lines and numbers only, none of the refused answer.
    assert added == "".join(
        f"\n\n{line}" for line in (_declared_directive(case.rule), *case.numbers)
    )
    for marker in _ANSWER_MARKERS:
        assert marker not in _outbound(second).lower()


_CI_SOURCE = Path(__file__).parents[2] / "fixtures/delegation/omn18300/ci_source.txt"


@pytest.mark.asyncio
async def test_second_model_on_the_same_floor_ends_the_run_beside_a_stated_limit() -> (
    None
):
    # A limit a re-ask states is recorded with the floor rules. It is not a
    # floor rule, so it must not make two identical floor failures look
    # different.
    prompt = _CI_SOURCE.read_text(encoding="utf-8") + "Answer in at most 2 sentences."
    deterministic, heuristic = resolve_task_class_dod_checks("reasoning", prompt)
    cid = uuid4()
    handler = HandlerDelegationWorkflow()
    await handler.handle(
        ModelDelegationRequest(
            prompt=prompt,
            task_type="reasoning",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )

    async def ask(model: str) -> list[object]:
        await handler.handle(
            _routing_decision(cid, model).model_copy(
                update={
                    "task_type": "reasoning",
                    "selected_model": model,
                    "dod_deterministic": deterministic,
                    "dod_heuristic": heuristic,
                }
            )
        )
        gate_intent = next(
            e
            for e in await handler.handle(
                ModelInferenceResponseData(
                    correlation_id=cid,
                    content="### ANSWER\n" + " ".join([_SENTENCE] * 3),
                    model_used=model,
                    latency_ms=50,
                )
            )
            if isinstance(e, ModelQualityGateIntent)
        )
        return list(
            await handler.handle(HandlerQualityGateIntent().handle(gate_intent))
        )

    first = await ask("first-model")
    assert any(isinstance(e, ModelRoutingIntent) for e in first)
    (attempt,) = handler._workflows[cid].escalation_history
    assert attempt.deterministic_failure_rules == (
        "required_input_content",
        "within_sentence_limit",
    )

    second = await ask("second-model")
    assert not any(isinstance(e, ModelRoutingIntent) for e in second)
    (failed,) = [e for e in second if isinstance(e, ModelDelegationFailed)]
    assert failed.terminal_failure_reason == "repeated_deterministic_floor"
    assert "failed_rules=required_input_content" in failed.failure_reason
    assert "within_" not in failed.failure_reason


@pytest.mark.asyncio
async def test_only_a_blocking_failed_rule_with_a_directive_is_recorded() -> None:
    cid = uuid4()
    handler = HandlerDelegationWorkflow()
    await handler.handle(
        ModelDelegationRequest(
            prompt="Summarize the harbor report in at most 2 sentences.",
            task_type="summarization",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    await handler.handle(
        _routing_decision(cid, "first").model_copy(
            update={"task_type": "summarization", "dod_deterministic": ()}
        )
    )
    await handler.handle(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="### ANSWER\n" + _SENTENCE,
            model_used="test-model",
            latency_ms=50,
        )
    )
    await handler.handle(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=False,
            quality_score=0.2,
            fail_category="fail_heuristic",
            failure_reasons=("refused",),
            fallback_recommended=True,
            rule_evaluations=tuple(
                ModelQualityRuleEvaluation(
                    rule=rule, enforcement=enforcement, passed=passed
                )
                for rule, enforcement, passed in (
                    ("within_sentence_limit", "blocking", False),
                    ("within_word_limit", "scored", False),
                    ("final_artifact_only", "blocking", True),
                    ("no_refusal", "blocking", False),
                )
            ),
        )
    )

    (attempt,) = handler._workflows[cid].escalation_history
    assert attempt.deterministic_failure_rules == ("within_sentence_limit",)
