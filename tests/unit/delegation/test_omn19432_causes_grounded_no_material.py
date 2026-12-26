# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A why question with no material attached is answered, not told "unknown" (OMN-19432).

The cause rule judges an answer against evidence the request hands over. A
one-line why question hands over none, so the rule is not stated, the gate does
not judge it, and a reply whose only content is that the cause is unknown is not
accepted. A why question with material keeps the rule.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.delegation.acceptance_directives import (
    acceptance_rule_names,
    render_acceptance_directives,
    state_prompt_for_task_class,
)
from omnimarket.handlers import task_context
from omnimarket.handlers.task_context import Passage
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.grounding_checks import (
    resolve_cause_grounding_policy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_task_class_dod_checks,
)

pytestmark = pytest.mark.unit

_RULE = "causes_grounded"
_DIRECTIVE = "State only a cause the input gives."
_UNANSWERED = "UNANSWERED"

_BARE = (
    "Why is the sky blue?",
    "Why does bread rise when it is baked?",
    "why do leaves change colour in autumn",
    "Why did the nightly deploy fail?",
)

_WITH_MATERIAL = (
    "Why did the job stop?\n\nstep 4/9: running tests\nKilled",
    "Why does this fail now?\n-    return cache.get(key)\n+    return cache.pop(key)",
    "Why did the job stop? ```exit code 137```",
    "Why did the nightly deploy fail?\nThe disk on the build worker was full.",
)

_NON_ANSWERS = (
    "The cause is unknown.",
    "### ANSWER\n\nThe cause is unknown. The input does not say why.",
    "Cause: unknown",
    # The local model's own reply, dev lane run b0921b64.
    "### ANSWER\n\nI cannot answer this question because no input describing the "
    "nightly deploy failure has been provided. The cause is unknown. No "
    "information about the deploy, its logs, its environment, or its failure "
    "symptoms has been supplied, so there is no basis on which to identify or "
    "reason about any specific cause.\n\nIf you share the relevant input, such as "
    "error logs, pipeline output, or a description of what happened, I can "
    "identify the cause and explain the reasoning behind each point.",
)

_ANSWER = (
    "### ANSWER\n\nThe sky looks blue because air molecules scatter short "
    "wavelengths of sunlight far more strongly than long ones, so blue light "
    "reaches the eye from every part of the sky. At sunset the path through the "
    "air is longer, so most of the blue has scattered away and red remains."
)


def _stated(prompt: str) -> str:
    deterministic, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)
    return (
        render_acceptance_directives(
            acceptance_rule_names(
                dod_deterministic=deterministic,
                dod_heuristic=heuristic,
                acceptance_criteria=(),
                quality_contract_mode="extend",
            )
        )
        or ""
    )


def _gate(content: str, prompt: str) -> ModelQualityGateResult:
    deterministic, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="research",
            llm_response_content=content,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=prompt,
    )


@pytest.mark.parametrize("prompt", _BARE)
def test_bare_question_is_not_told_the_rule(prompt: str) -> None:
    _, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)

    assert _RULE not in heuristic
    assert _DIRECTIVE not in _stated(prompt)


@pytest.mark.parametrize("prompt", _BARE)
def test_bare_question_is_not_judged_by_the_rule(prompt: str) -> None:
    result = _gate(_ANSWER, prompt)

    assert all(row.rule != _RULE for row in result.rule_evaluations)
    assert result.passed is True, result.failure_reasons


@pytest.mark.parametrize("prompt", _WITH_MATERIAL)
def test_material_keeps_the_rule_and_refuses_an_invented_cause(prompt: str) -> None:
    assert _DIRECTIVE in _stated(prompt)

    result = _gate(
        "The job stopped because a cosmic ray flipped a memory bit inside the "
        "scheduler, which then terminated the whole process tree at once.",
        prompt,
    )

    assert result.passed is False
    assert any(row.rule == _RULE and not row.passed for row in result.rule_evaluations)


@pytest.mark.parametrize(
    ("prompt", "armed"),
    [("Why did the job stop?", True), ("Name three colors", False)],
)
def test_material_given_beside_the_prompt_counts(
    monkeypatch: pytest.MonkeyPatch, prompt: str, armed: bool
) -> None:
    attached = task_context.TaskContext(texts=(Passage("exit code 137"),))
    monkeypatch.setattr(task_context, "given", lambda: attached)

    _, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)

    assert (_RULE in heuristic) is armed


@pytest.mark.parametrize("content", _NON_ANSWERS)
@pytest.mark.parametrize("prompt", _BARE)
def test_unknown_only_reply_to_a_bare_question_is_refused(
    content: str, prompt: str
) -> None:
    result = _gate(content, prompt)

    assert result.passed is False
    assert any(_UNANSWERED in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )


@pytest.mark.parametrize(
    "content",
    [
        _ANSWER,
        "The exact cause is unknown, but the usual reason is that air scatters "
        "blue light more strongly than red light.",
        "It is unknown why some people see it as violet. Air molecules scatter "
        "short wavelengths most, so the sky reads as blue to human eyes.",
    ],
)
def test_reply_that_answers_is_not_called_unanswered(content: str) -> None:
    result = _gate(content, "Why is the sky blue?")

    assert not any(_UNANSWERED in reason for reason in result.failure_reasons)


def test_unknown_stays_accepted_where_material_was_handed_over() -> None:
    prompt = _WITH_MATERIAL[0]

    result = _gate("The cause is unknown: the log does not say why.", prompt)

    assert not any(_UNANSWERED in reason for reason in result.failure_reasons)


def test_task_asking_no_cause_is_not_judged_unanswered() -> None:
    result = _gate("Cause: unknown", "What is the status of the build?")

    assert not any(_UNANSWERED in reason for reason in result.failure_reasons)


def _attach_a_log(monkeypatch: pytest.MonkeyPatch) -> None:
    attached = task_context.TaskContext(
        texts=(Passage("2026-01-01T00:00:00 ERROR worker exited with code 137"),)
    )
    monkeypatch.setattr(task_context, "given", lambda: attached)


def test_unknown_is_accepted_beside_an_attached_log_with_facts_stated_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a log attached, the model is told to say unknown; the gate takes it."""
    _attach_a_log(monkeypatch)
    prompt = "Why did OMN-123 fail on run_id?"
    stated = task_context.with_context(
        state_prompt_for_task_class(prompt=prompt, task_class="research"),
        task_context.given(),
    )
    deterministic, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)

    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="research",
            llm_response_content="The cause is unknown.",
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=stated,
    )

    assert _DIRECTIVE in _stated(prompt)
    assert not any(_UNANSWERED in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )


@pytest.mark.parametrize(
    "prompt",
    [
        "Why is the sky blue?\nExplain it simply.",
        "Why is the sky blue?\n\nPlease answer in one short paragraph.",
        "Why is the sky blue?\nKeep it under 100 words.\nThanks!",
        "Why is the sky blue?\nI am just curious.",
    ],
)
def test_a_second_line_on_how_to_answer_is_not_material(prompt: str) -> None:
    result = _gate(_ANSWER, prompt)

    assert _DIRECTIVE not in _stated(prompt)
    assert all(row.rule != _RULE for row in result.rule_evaluations)
    assert result.passed is True, result.failure_reasons


@pytest.mark.parametrize(
    "prompt",
    [
        *_WITH_MATERIAL,
        "The disk on the build worker was full.\nWhy did the nightly deploy fail?",
        "Why did the copy stop?\nNo space left on device",
        "Why did the job stop?\nExplain it simply.\nrunner lost contact at step 4",
    ],
)
def test_evidence_keeps_the_rule_with_the_stricter_reading(prompt: str) -> None:
    assert _DIRECTIVE in _stated(prompt)


@pytest.mark.parametrize(
    "content",
    ["Nobody knows for certain why.", "No one really knows why."],
)
def test_nobody_knows_why_is_read_as_unanswered(content: str) -> None:
    result = _gate(content, "Why is the sky blue?")

    assert any(_UNANSWERED in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )


@pytest.mark.parametrize("attached", [False, True])
@pytest.mark.parametrize(
    "prompt",
    [
        *_BARE,
        *_WITH_MATERIAL,
        "Why is the sky blue?\nExplain it simply.",
        "Why did OMN-123 fail on run_id?",
        "Why did OMN-123 fail on run_id?\nThe store held no record of it.",
    ],
)
def test_the_prompt_side_and_the_gate_read_material_alike(
    monkeypatch: pytest.MonkeyPatch, prompt: str, attached: bool
) -> None:
    """Told the rule, "unknown" is accepted; not told it, "unknown" is refused."""
    if attached:
        _attach_a_log(monkeypatch)
    stated = task_context.with_context(
        state_prompt_for_task_class(prompt=prompt, task_class="research"),
        task_context.given(),
    )
    deterministic, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)

    result = delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="research",
            llm_response_content="The cause is unknown.",
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=stated,
    )

    refused = any(_UNANSWERED in reason for reason in result.failure_reasons)
    assert refused is (_RULE not in heuristic)


def test_the_facts_block_marker_is_the_one_the_composer_writes() -> None:
    stated = state_prompt_for_task_class(
        prompt="Why did OMN-123 fail on run_id?", task_class="research"
    )
    marker = resolve_cause_grounding_policy().stated_task_marker

    assert marker is not None
    assert stated.endswith(marker + "Why did OMN-123 fail on run_id?")


# The second reader's inputs on head 3f802634 (2026-12-26T17:16:14Z).
_NO_MATERIAL_ATTACHED = (
    *(
        f"Why is the sky blue?\n{line}"
        for line in (
            "Plain words only.",
            "Two or three sentences.",
            "No lists, please.",
            "ELI5",
            "For a ten year old.",
            "Not too long.",
            "Concise, please.",
            "Help me understand.",
            "My daughter asked me this at breakfast.",
        )
    ),
    "Hi there!\nWhy is the sky blue?",
)


@pytest.mark.parametrize("prompt", _NO_MATERIAL_ATTACHED)
def test_reader_prompts_with_no_material_are_answered(prompt: str) -> None:
    result = _gate(_ANSWER, prompt)

    assert _DIRECTIVE not in _stated(prompt)
    assert result.passed is True, result.failure_reasons


@pytest.mark.parametrize(
    "content",
    [
        "## Analysis\n- The answer is unknown.\n- Why it happens is a mystery.\n"
        "## Conclusion\nWe don't know why. Nobody can say for sure, because that "
        "is not known.",
        "Nobody can say why.",
        "We don't know why.",
        "I am not sure why.",
        "That is not known.",
    ],
)
def test_reader_unknown_only_replies_are_refused(content: str) -> None:
    result = _gate(content, "Why is the sky blue?")

    assert result.passed is False
    assert any(_UNANSWERED in reason for reason in result.failure_reasons), (
        result.failure_reasons
    )
