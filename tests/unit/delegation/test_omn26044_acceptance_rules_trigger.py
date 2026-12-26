# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A task-class rule is stated and graded only when the prompt calls for it (OMN-26044).

Measured 2026-12-16 on the released client omninode-onex 0.0.4 (omnimarket
0.4.344), five plain prompts, the customer's own OpenRouter key and the local
model. Every prompt was sent the task class's acceptance-rules block whatever
it asked:

* "What is 2+2?" is classed research and was told to state only a cause the
  input gives. OpenRouter (openai/gpt-4o-mini) answered ``The cause is
  unknown.``; the local model appended ``Cause: unknown``.
* "go ahead" falls back to document and was told the number and operator-voice
  rules. OpenRouter answered with the rules block itself; the local model
  refused for want of a deliverable.

Both triggers are declared in ``task_class_contracts.v1.yaml``: each rule's
``waived_unless_prompt_matches``, and the ``conversational`` response shape for
a prompt that states no task. The DoD resolved from the prompt is the one list
the model is told and the gate grades.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.acceptance_directives import (
    ACCEPTANCE_DIRECTIVES_HEADER,
    acceptance_rule_names,
    render_acceptance_directives,
)
from omnimarket.delegation.deliverable_extraction import (
    extract_deliverable,
    resolve_task_class_deliverable_contract,
)
from omnimarket.enums.enum_requested_response_shape import EnumRequestedResponseShape
from omnimarket.inference.task_class_authority import resolve_quality_rule
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    resolve_requested_shape_for_prompt,
    resolve_task_class_dod_checks,
)

pytestmark = pytest.mark.unit

#: The five prompts of the 2026-12-16 customer-path run, with the class each
#: was resolved to on that run (receipts de4e8f17, 18295627, bb1edc17,
#: 35972fb7, b379c803).
FIVE_PROMPTS: tuple[tuple[str, str], ...] = (
    ("What is 2+2?", "research"),
    ("Say hello", "document"),
    ("Name three colors", "document"),
    ("go ahead", "document"),
    ("Summarize: the sky is blue", "document"),
)

_DRAFT_PROMPT = (
    "Draft a reply to the vendor. Their email says: we shipped 3 of the 5 "
    "pallets on Monday and the rest go out once you approve the revised quote."
)
_WHY_PROMPT = "Why did the nightly deploy fail?"
_CAUSE_PROMPT = (
    "The build log below ends in exit code 137. What caused the job to stop?\n\n"
    "step 4/9: running tests\nKilled"
)


def _stated_block(task_type: str, prompt: str) -> str | None:
    deterministic, heuristic = resolve_task_class_dod_checks(task_type, prompt=prompt)
    return render_acceptance_directives(
        acceptance_rule_names(
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
            acceptance_criteria=(),
            quality_contract_mode="extend",
        )
    )


# ---------------------------------------------------------------------------
# 1. A rule applies only when the prompt calls for it (stated AND graded).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rule", ["causes_grounded", "numbers_grounded", "operator_voice"]
)
def test_each_rule_declares_its_trigger_in_the_contract(rule: str) -> None:
    declared = resolve_quality_rule(rule)

    assert declared is not None
    assert declared.waived_unless_prompt_matches, (
        f"{rule} must declare the prompts it applies to in the contract"
    )


@pytest.mark.parametrize(
    ("prompt", "armed"),
    [
        ("What is 2+2?", False),
        ("Name three colors", False),
        ("Summarize: the sky is blue", False),
        ("Describe the history of the printing press in Europe.", False),
        # OMN-19432: asking why with nothing attached keeps no cause rule.
        (_WHY_PROMPT, False),
        (_CAUSE_PROMPT, True),
        ("Find out the root cause of the 502s on the gateway.", False),
        (
            "Find out the root cause of the 502s.\nupstream timed out (110)",
            True,
        ),
    ],
)
def test_causes_grounded_applies_only_to_a_prompt_that_asks_why(
    prompt: str, armed: bool
) -> None:
    _, heuristic = resolve_task_class_dod_checks("research", prompt=prompt)

    assert ("causes_grounded" in heuristic) is armed


@pytest.mark.parametrize(
    ("prompt", "armed"),
    [
        ("go ahead", False),
        ("Name three colors", False),
        ("What is 2+2?", False),
        ("Summarize: the sky is blue", False),
        ("explain what a calendar app needs", False),
        (_DRAFT_PROMPT, True),
        ("Should we approve the vendor's revised quote?", True),
        ("Write a status update for the team.", True),
    ],
)
@pytest.mark.parametrize("rule", ["numbers_grounded", "operator_voice"])
def test_document_rules_apply_only_to_a_document_or_decision_task(
    rule: str, prompt: str, armed: bool
) -> None:
    _, heuristic = resolve_task_class_dod_checks("document", prompt=prompt)

    assert (rule in heuristic) is armed


def test_a_long_input_keeps_every_grounding_rule() -> None:
    """A real document task with an input body keeps the floors it had."""
    report = "\n".join(f"- lane {n}: merged 4 PRs, 2 red" for n in range(1, 8))
    prompt = f"Turn this lane report into a summary for the team.\n\n{report}"

    _, heuristic = resolve_task_class_dod_checks("document", prompt=prompt)

    assert {"numbers_grounded", "operator_voice"} <= set(heuristic)


def test_no_prompt_keeps_the_class_band_unchanged() -> None:
    """A caller with no prompt to offer waives nothing, as before."""
    _, research = resolve_task_class_dod_checks("research")
    _, document = resolve_task_class_dod_checks("document")

    assert "causes_grounded" in research
    assert {"numbers_grounded", "operator_voice"} <= set(document)


# ---------------------------------------------------------------------------
# 2. A short prompt that states no task gets no acceptance-rules block.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "prompt",
    ["go ahead", "ok", "thanks!", "What is 2+2?", "Is Paris in France?"],
)
def test_a_prompt_that_states_no_task_resolves_conversational(prompt: str) -> None:
    assert (
        resolve_requested_shape_for_prompt(prompt)
        is EnumRequestedResponseShape.CONVERSATIONAL
    )


@pytest.mark.parametrize(
    "prompt",
    [
        "Name three colors",
        "Summarize: the sky is blue",
        _WHY_PROMPT,
        _CAUSE_PROMPT,
        _DRAFT_PROMPT,
        "Should we ship it?",
        "What are the tradeoffs of MVCC versus locking?",
        "How does MVCC work?",
        "What is MVCC? Include references.",
        "What is 2+2?\n\nShow the working in two steps.",
        "word " * 120 + "?",
    ],
)
def test_a_prompt_that_states_a_task_is_not_conversational(prompt: str) -> None:
    assert (
        resolve_requested_shape_for_prompt(prompt)
        is not EnumRequestedResponseShape.CONVERSATIONAL
    )


def test_a_declared_shape_outranks_conversational() -> None:
    assert (
        resolve_requested_shape_for_prompt("Say hello")
        is EnumRequestedResponseShape.EXACT_LITERAL
    )


@pytest.mark.parametrize(("prompt", "task_type"), FIVE_PROMPTS[:4])
def test_none_of_the_four_conversational_prompts_is_sent_a_rules_block(
    prompt: str, task_type: str
) -> None:
    assert _stated_block(task_type, prompt) is None


@pytest.mark.parametrize("task_type", ["research", "document"])
def test_a_conversational_prompt_is_graded_on_the_short_form_band(
    task_type: str,
) -> None:
    _, heuristic = resolve_task_class_dod_checks(task_type, prompt="go ahead")

    assert heuristic == ("no_refusal", "short_form_adequacy")


def test_a_conversational_reply_needs_no_marker() -> None:
    """The recorded local reply to "go ahead" (no marker) is the answer."""
    reply = (
        "I don't have any prior context or task in this conversation to continue "
        "from. Could you let me know what you'd like me to work on?\n\n"
        "- A document you want written\n- A topic you need explained"
    )

    extracted = extract_deliverable(
        reply,
        resolve_task_class_deliverable_contract("document", None),
        requested_shape=EnumRequestedResponseShape.CONVERSATIONAL,
    )

    assert extracted.refusal is None
    assert extracted.deliverable == reply


def test_a_document_task_is_still_told_the_rules_it_is_graded_on() -> None:
    stated = _stated_block("document", _DRAFT_PROMPT)

    assert stated is not None
    assert stated.startswith(ACCEPTANCE_DIRECTIVES_HEADER)
    assert "Use only numbers that appear in the input." in stated
    assert "Do not approve, consent to, authorize" in stated


def test_a_why_question_is_still_told_the_cause_rule() -> None:
    stated = _stated_block("research", _CAUSE_PROMPT)

    assert stated is not None
    assert "State only a cause the input gives." in stated
