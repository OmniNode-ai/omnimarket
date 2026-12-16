# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Cut a trailing echo of the request's acceptance requirements from a reply (OMN-17427)."""

from __future__ import annotations

import re
from typing import Any

from omnibase_core.models.delegation.wire.model_quality_gate import (
    EnumQualityRuleEnforcement,
    ModelQualityRuleEvaluation,
)

from omnimarket.delegation.acceptance_directives import (
    ACCEPTANCE_DIRECTIVES_HEADER,
)
from omnimarket.models.delegation.wire.model_quality_gate import ModelQualityGateResult

_MARKER_DECORATION = "*_` \t"

#: A list item line: ``- x``, ``* x``, ``+ x``, a bullet character, or ``1. x``.
_LIST_ITEM_LINE = re.compile(r"^[ \t]*(?:[-*+\u2022]|\d+[.)])[ \t]+\S")


def _normalize_directives_header(line: str) -> str:
    text = line.strip().strip(_MARKER_DECORATION + "#").strip()
    text = text.rstrip(":").strip(_MARKER_DECORATION)
    return " ".join(text.split()).casefold()


def echoed_directives_start(raw_content: str, start: int) -> int | None:
    """Offset where a trailing echo of the acceptance requirements begins, or ``None``.

    The request's user turn ends with ``ACCEPTANCE_DIRECTIVES_HEADER`` and one
    list item per blocking rule (``acceptance_directives``). A model sometimes
    copies that block after its answer. The copy is the product's own wording,
    so grading it grades the request: measured 2026-12-08 on the C29 customer
    path (published omnimarket 0.4.335, openrouter, a document task), the echoed
    rule "do not ... tell anyone to go ahead" tripped the operator-voice veto on
    the first attempt of 3 of 6 runs, and on both attempts of the probe run that
    returned the task to the customer unanswered.

    Only a TRAILING block is an echo: the header line, after the deliverable
    start, followed by nothing but blank lines and list items to the end. A
    header followed by any other line is left in the deliverable.
    """
    header = _normalize_directives_header(ACCEPTANCE_DIRECTIVES_HEADER)
    lines = raw_content[start:].splitlines(keepends=True)
    offset = start
    header_at: int | None = None
    for line in lines:
        if header_at is None:
            if _normalize_directives_header(line) == header:
                header_at = offset
        elif line.strip() and _LIST_ITEM_LINE.match(line) is None:
            header_at = None
            if _normalize_directives_header(line) == header:
                header_at = offset
        offset += len(line)
    return header_at


def cut_echoed_directives(raw_content: str, start: int) -> tuple[int, int]:
    """The end of the answer and the characters of a trailing echo cut from it.

    The answer runs from ``start`` to the end of ``raw_content``; a trailing echo
    of the acceptance requirements, and the blank lines before it, are left out.
    """
    end = len(raw_content)
    echo_start = echoed_directives_start(raw_content, start)
    if echo_start is None:
        return end, 0
    echoed = end - echo_start
    end = echo_start
    while end > start and raw_content[end - 1].isspace():
        end -= 1
    return end, echoed


#: The gate check name recorded on a reply that held nothing but the echo.
ECHO_ONLY_CHECK_NAME = "answer_present_after_echo_cut"

#: The gate failure reason for a reply that held nothing but the echo (OMN-26044).
#: ``WEAK_OUTPUT`` so the ladder retries or climbs; the reply is our own rules
#: repeated, not an empty answer and not a spent output budget.
ECHO_ONLY_GATE_FAILURE_REASON = (
    "WEAK_OUTPUT: the reply only repeated the request's acceptance requirements "
    "and held no answer, so the next attempt is sent without them"
)


def is_echo_only_reply(deliverable: str, echoed_directive_chars: int) -> bool:
    """Whether the echo cut left nothing of the reply (OMN-26044).

    Measured 2026-12-16 on the released client (omninode-onex 0.0.4), prompt
    "go ahead" on OpenRouter (openai/gpt-4o-mini): the reply was the marker line
    and the request's rules block, the cut left an empty answer, and the gate
    vetoed it as an empty answer after spent output on both attempts.
    """
    return echoed_directive_chars > 0 and not deliverable.strip()


def conversational_extraction_fields(raw_content: str) -> dict[str, Any] | None:
    """Extraction fields for a whole-reply answer to a prompt that states no task (OMN-26044).

    A prompt that states no task is not asked for the marker, so its whole reply
    is the answer. Measured on the local model: "go ahead" answered with a
    clarifying question and no marker, refused as an unmarked reply. ``None``
    when the reply is blank.
    """
    stripped = raw_content.strip()
    if not stripped:
        return None
    start = raw_content.index(stripped)
    return {
        "deliverable": stripped,
        "preamble_chars": start,
        "deliverable_start": start,
        "deliverable_end": start + len(stripped),
        "raw_chars": len(raw_content),
        "refusal": None,
        "contract_failure_reasons": (),
    }


def echo_free_span(
    raw_content: str, start: int, end: int, marker_start: int, echoed: int
) -> tuple[int, int]:
    """The answer span after an echo cut that left nothing behind the marker (OMN-26044).

    The reply the model wrote before the marker, minus the echoed rules (already
    cut), is the answer it gave; an echo with nothing before it stays empty and
    the gate refuses it as an echo. Any other span is returned unchanged.
    """
    before = raw_content[:marker_start].strip()
    if echoed and not raw_content[start:end].strip() and before:
        start = raw_content.index(before)
        return start, start + len(before)
    return start, end


def gate_result_for_echo_only_reply(
    result: ModelQualityGateResult,
    deliverable: str,
    echoed_directive_chars: int,
) -> ModelQualityGateResult:
    """Refuse a reply that only echoed the request's rules as an echo (OMN-26044).

    The gate judged the empty text the echo cut left, and a provider that billed
    output tokens for it read as a spent budget ("the response is empty after N
    output tokens were spent"): measured 2026-12-16 on the released client,
    prompt "go ahead", both attempts, and the customer was told no model
    answered. The reply was our own rules repeated. It is refused under its own
    ``WEAK_OUTPUT`` reason, so the ladder retries (without the rules) or climbs,
    and never as an empty-answer veto. Any other result is returned unchanged.
    """
    if not is_echo_only_reply(deliverable, echoed_directive_chars):
        return result
    return result.model_copy(
        update={
            "passed": False,
            "fail_category": "fail_deterministic",
            "quality_score": 0.0,
            "failure_reasons": (ECHO_ONLY_GATE_FAILURE_REASON,),
            "fallback_recommended": True,
            "rule_evaluations": (
                ModelQualityRuleEvaluation(
                    rule=ECHO_ONLY_CHECK_NAME,
                    enforcement=EnumQualityRuleEnforcement.BLOCKING,
                    passed=False,
                    detail=ECHO_ONLY_GATE_FAILURE_REASON,
                ),
            ),
        }
    )
