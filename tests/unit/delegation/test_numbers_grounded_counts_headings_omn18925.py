# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A correct count of the input's own headings is a fact of the input (OMN-18925).

Summaries of a document with one heading per item open with the count of those
headings ("six handlers", "seven handler modules"). The input never writes that
number, so the number check refused right answers. A count the headings do not
prove stays refused.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_numbers_grounded import (
    HandlerNumbersGrounded,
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

_NAMES = ("intake", "routing", "ledger", "replay", "cleanup", "report")


def _document(headings: tuple[str, ...], *, opening: str = "") -> str:
    sections = "\n\n".join(
        f"## {heading}\n\nThis part takes one request and returns one result."
        for heading in headings
    )
    return (
        "Summarize the following document for an engineer who has not read it.\n\n"
        f"<document>\n{opening}{sections}\n</document>\n"
    )


_HANDLERS = _document(tuple(f"handler_{name}" for name in _NAMES))
_PLAIN = _document(("Scope", "Design", "Rollout"), opening="# Release notes\n\n")


def _ungrounded(source: str, answer: str) -> tuple[str, ...]:
    _, evaluated, rows = HandlerNumbersGrounded().handle(answer, _with_a_number(source))
    assert evaluated is True
    return tuple(row.looked_up_as for row in rows)


def _with_a_number(source: str) -> str:
    """The check is skipped for an input with no number, so give it one."""
    return f"{source}\nThe notes are from build 41."


def _gate(prompt: str, answer: str) -> ModelQualityGateResult:
    deterministic, heuristic = resolve_task_class_dod_checks("summarization", prompt)
    return delta(
        ModelQualityGateInput(
            correlation_id=uuid4(),
            task_type="summarization",
            llm_response_content=answer,
            dod_deterministic=deterministic,
            dod_heuristic=heuristic,
        ),
        grounding_source=prompt,
    )


@pytest.mark.parametrize(
    "answer",
    [
        "The document describes six handlers.",
        "The document describes six effect handlers.",
        "This document describes six request handlers.",
        "The document describes six handler modules.",
        "The document covers six handler descriptions.",
        "This document describes six handler/effect components.",
        "It has 6 sections.",
        "It has six headings.",
    ],
)
def test_a_correct_count_of_headings_is_grounded(answer: str) -> None:
    assert _ungrounded(_HANDLERS, answer) == ()


@pytest.mark.parametrize(
    ("answer", "refused"),
    [
        ("The document describes five handlers.", "5"),
        ("The document describes seven handler modules.", "7"),
        ("This document describes five request handlers.", "5"),
        ("It has 7 sections.", "7"),
    ],
)
def test_a_wrong_count_of_headings_is_still_refused(answer: str, refused: str) -> None:
    assert _ungrounded(_HANDLERS, answer) == (refused,)


@pytest.mark.parametrize(
    "answer",
    [
        "The system has six deployments.",
        "It runs on six lab machines.",
        "The handlers make six retries.",
        "It ships six handler tests.",
        "It has six billing modules.",
        "It has six components.",
    ],
)
def test_the_heading_count_proves_no_count_of_another_thing(answer: str) -> None:
    assert _ungrounded(_HANDLERS, answer) == ("6",)


def test_a_title_above_the_sections_is_not_one_of_them() -> None:
    assert _ungrounded(_PLAIN, "The notes have three sections.") == ()
    assert _ungrounded(_PLAIN, "The notes have four sections.") == ("4",)


def test_a_heading_that_only_starts_with_a_word_does_not_count_that_thing() -> None:
    source = _document(("Test plan", "Test results"))

    assert _ungrounded(source, "It lists two tests.") == ("2",)


def test_numbered_headings_count_their_label() -> None:
    source = _document(("Phase 4", "Phase 5", "Phase 6"))

    assert _ungrounded(source, "The plan has three phases.") == ()


def test_a_comment_in_a_code_block_is_not_a_heading() -> None:
    source = _document(
        ("Scope", "Design"), opening="```sh\n## alpha\n## beta\n## gamma\n```\n\n"
    )

    assert _ungrounded(source, "It has two sections.") == ()
    assert _ungrounded(source, "It has five sections.") == ("5",)


def test_a_request_that_forbids_counting_is_still_obeyed() -> None:
    source = f"Do not count anything.\n\n{_HANDLERS}"

    assert _ungrounded(source, "The document describes six handlers.") == ("6",)


def test_the_gate_passes_the_right_count_and_refuses_the_wrong_one() -> None:
    body = "".join(f"\n- handler_{name} returns one result." for name in _NAMES)
    prompt = _with_a_number(_HANDLERS)

    right = _gate(prompt, f"The document describes six handlers:\n{body}")
    wrong = _gate(prompt, f"The document describes five handlers:\n{body}")

    assert right.passed is True, right.failure_reasons
    assert "numbers_grounded" not in right.skipped_checks
    assert wrong.passed is False
    assert "number:5 (five)" in wrong.ungrounded_identifiers


def test_words_inside_the_document_are_not_a_request() -> None:
    source = _document(
        ("Scope", "Design"), opening="It only counts the numbers it is given.\n\n"
    )

    assert _ungrounded(source, "It has two sections.") == ()


@pytest.mark.parametrize("place", ["before", "after"])
def test_a_request_outside_the_document_still_forbids(place: str) -> None:
    order = "Do not count anything."
    source = f"{order}\n{_PLAIN}" if place == "before" else f"{_PLAIN}\n{order}"

    assert _ungrounded(source, "The notes have three sections.") == ("3",)


def test_every_use_of_the_number_has_to_count_the_headings() -> None:
    answer = "The document describes six handlers and six deployments."

    assert _ungrounded(_HANDLERS, answer) == ("6",)
