# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC61: ``accurate`` refuses a disclaimer about the answer, not a report.

A document answer that says "the second host is not verified" reports the state
of the thing it describes. An answer that says "I could not verify this" or
"this answer is unverified" disclaims itself. The bare phrase used to veto both,
so a long report was refused for two words inside its text.

Every case is planted both ways: the same phrase, once about a subject and once
about the answer.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    _check_accurate,
    _check_accurate_summary,
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models import (
    ModelQualityGateInput,
)

pytestmark = pytest.mark.unit

_ACCURACY_VETO = "explicitly disclaims accuracy"

_REPORTS_ABOUT_THE_SUBJECT = (
    "The second host is not verified.",
    "The second host is not verified yet; the first one is.",
    "Two rows of the table are unverified.",
    "The scan found 0 unverified secrets and 3 unverified findings.",
    "The field score_unverified_because lists the reasons.",
    "- second host: not verified",
    "| second host | not verified |",
    "| unverified | 3 |",
    "Unverified rows are listed in the second table.",
    "Not verified: the second host.",
    "The runner cannot verify the signature of the image.",
    "The deploy job was unable to verify the certificate.",
    "The agent could not verify the token and exits with code 3.",
    "The owner of the queue is not sure why it stalled.",
    "The host clock may be inaccurate after a suspend.",
    "The ticket was closed without evidence.",
    "I checked the first host, and the second host is not verified.",
    "This host is not verified.",
    "These hosts are unverified.",
    "The table provided by the vendor is unverified.",
    "A user who joins in this session is not verified.",
    "The signature of this release is not verified by the installer.",
)

_DISCLAIMERS_ABOUT_THE_ANSWER = (
    "I could not verify that the migration ran.",
    "I couldn't verify the count.",
    "I cannot verify these figures, but the job passed.",
    "I was unable to verify the second host.",
    "We have not verified the second host.",
    "I read the log but cannot verify the count.",
    "This answer is unverified.",
    "This is not verified against the log.",
    "Note: this has a gap and is unverified.",
    "The following is unverified:",
    "Treat these figures as unverified.",
    "The numbers may be inaccurate.",
    "This information might be inaccurate.",
    "My count is unverified.",
    "Unverified.",
    "**Not verified.**",
    "Note: not verified against a live system.",
    "Cannot verify the count from the material given.",
    "Not sure about the second host.",
    "I am not sure the count is right.",
    "I don't know whether the deploy finished.",
    "The count is unverified in this session.",
    "The count is unverified here.",
    "The information provided is unverified.",
    "These findings are unverified.",
    "The file could not be read in this session, so the premise is unverified.",
)


@pytest.mark.parametrize("answer", _REPORTS_ABOUT_THE_SUBJECT)
def test_a_report_about_the_subject_passes(answer: str) -> None:
    assert _check_accurate(answer) is None, _check_accurate(answer)


@pytest.mark.parametrize("answer", _DISCLAIMERS_ABOUT_THE_ANSWER)
def test_a_disclaimer_about_the_answer_is_refused(answer: str) -> None:
    reason = _check_accurate(f"The first host runs the job. {answer}")
    assert reason is not None
    assert _ACCURACY_VETO in reason


@pytest.mark.parametrize("answer", _REPORTS_ABOUT_THE_SUBJECT)
def test_a_summary_report_about_the_subject_passes(answer: str) -> None:
    assert _check_accurate_summary(answer) is None


def test_the_offset_names_the_disclaimer_and_not_the_report() -> None:
    answer = "The second host is not verified. I could not verify the count."
    reason = _check_accurate(answer)
    assert reason is not None
    assert f"could not verify@offset={answer.index('could not verify')}" in reason
    assert "not verified@offset" not in reason


def test_an_omitted_writer_is_shared_by_both_phrases() -> None:
    reason = _check_accurate("Not sure what is needed and cannot verify it.")
    assert reason is not None
    assert "not sure@offset" in reason
    assert "cannot verify@offset" in reason
    assert _check_accurate("The runner is old and cannot verify it.") is None


def test_a_typographic_apostrophe_is_the_same_disclaimer() -> None:
    assert _check_accurate("I couldn\u2019t verify the count.") is not None


@pytest.mark.parametrize(
    ("answer", "vetoed"),
    [
        (
            "# Host report\n\nThe first host runs the delegation job and answers "
            "its health probe. The second host is not verified.\n",
            False,
        ),
        (
            "# Host report\n\nThe first host runs the delegation job and answers "
            "its health probe. This report is unverified.\n",
            True,
        ),
    ],
    ids=["report-about-a-host", "report-about-itself"],
)
def test_a_document_answer_through_the_gate(answer: str, vetoed: bool) -> None:
    result = delta(
        ModelQualityGateInput(
            correlation_id=UUID("0b6c1d3e-52a4-4a53-9b0f-2a5d7c9e1f10"),
            task_type="document",
            llm_response_content=answer,
            dod_deterministic=("response_non_empty",),
            dod_heuristic=("no_refusal", "accurate", "semantic_adequacy"),
        )
    )
    assert any(_ACCURACY_VETO in reason for reason in result.failure_reasons) is vetoed
