# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-18925: ``accurate`` refuses a disclaimer about the answer, not a reported fact.

The blocking rule ``accurate`` matched its phrases anywhere in the answer, so two
long document answers were refused for the words "not verified" in a sentence
about the thing the document described. A phrase refuses an answer only when it
speaks about the answer itself: the writer says it of their own work, or of the
answer. A phrase that reports the state of something else is a fact.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models import (
    ModelQualityGateInput,
)

pytestmark = pytest.mark.unit

_CORRELATION_ID = UUID("2d0c0f7a-3f0e-4c8b-9d2a-0b6c1e9a4f21")
_ACCURACY_VETO = "explicitly disclaims accuracy"

_REPORT_BODY = (
    "# Deployment status\n\n"
    "The first host runs the new release and its health check passes. "
)


def _reasons(answer: str, check: str = "accurate") -> tuple[str, ...]:
    return delta(
        ModelQualityGateInput(
            correlation_id=_CORRELATION_ID,
            task_type="document",
            llm_response_content=answer,
            dod_deterministic=("response_non_empty",),
            dod_heuristic=(check,),
        ),
    ).failure_reasons


def _vetoed(answer: str, check: str = "accurate") -> bool:
    return any(_ACCURACY_VETO in reason for reason in _reasons(answer, check))


@pytest.mark.parametrize(
    "statement",
    [
        "The second host is not verified.",
        "The deploy of the second host remains unverified.",
        "| second host | not verified |",
        "Status of the second host: not verified.",
        "- Second host: unverified",
        "The scan found 0 unverified secrets and 3 unverified findings.",
        "The script cannot verify the signature, so the job fails closed.",
        "A caller that is unable to verify the token gets a 401 answer.",
        "The owner of the queue is not sure which worker holds the lease.",
        "The sensor reading may be inaccurate below freezing.",
        "The second host is not verified, i.e. no probe has reached it.",
        "The I/O path of the second host is not verified.",
        "The gateway reports that the login could not verify the token.",
        "The claim shipped without evidence of a load test.",
        "Our second host is not verified.",
        "We run two hosts; the second one is not verified.",
        "The state of the second host is\nnot verified.",
    ],
)
def test_a_reported_fact_about_the_subject_passes(statement: str) -> None:
    answer = f"{_REPORT_BODY}{statement}\n\nThe next step is a second probe.\n"
    assert not _vetoed(answer), _reasons(answer)


@pytest.mark.parametrize(
    "disclaimer",
    [
        "I could not verify the deploy of the second host.",
        "I couldn't verify this.",
        "I cannot verify whether these values are accurate.",
        "We were unable to verify the second host.",
        "Cannot verify the file contents.",
        "**Unable to verify** the file contents.",
        "Overall, cannot verify the result.",
        "I am not sure the count is right.",
        "I don't know whether the deploy finished.",
        "This answer is unverified.",
        "This summary may be inaccurate and should not be relied on.",
        "This is not verified against the log.",
        "The numbers may be inaccurate.",
        "My total is unverified.",
        "Unverified.",
        "Not verified.",
        "The premise is unverified in this session.",
        "No file access was available, so the premise is unverified.",
        "The premise is unverified here: no file-reading tool is available.",
        "These figures could be inaccurate.",
        "- Unverified",
        "1. Cannot verify the file.",
    ],
)
def test_a_disclaimer_about_the_answer_still_refuses(disclaimer: str) -> None:
    answer = f"{_REPORT_BODY}{disclaimer}\n\nThe next step is a second probe.\n"
    assert _vetoed(answer), _reasons(answer)


def test_the_named_offset_is_the_first_occurrence_that_refuses() -> None:
    answer = "The second host is not verified. I have not verified the third."
    assert _reasons(answer) == (
        "TASK_MISMATCH: response explicitly disclaims accuracy: "
        f"not verified@offset={answer.rfind('not verified')}",
    )


def test_a_long_document_that_only_reports_the_words_passes() -> None:
    answer = "\n\n".join(
        f"## Part {index}\n\nThe node {index} is not verified by a live probe yet, "
        "and its state is recorded as unverified in the table."
        for index in range(60)
    )
    assert not _vetoed(answer), _reasons(answer)


def test_the_summary_form_keeps_its_own_phrase_list() -> None:
    assert not _vetoed("This answer is unverified.", "accurate_summary")
    assert _vetoed("I could not verify the job passed.", "accurate_summary")
    assert not _vetoed("The job log is not verified.", "accurate_summary")
