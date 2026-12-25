# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A trailing echo of the request's acceptance requirements is not the answer.

OMN-17427. The C29 customer run of 2026-12-08T12:57Z (published omnimarket
0.4.335, the customer's own openrouter key, a document task) returned the task
to the customer unanswered: the model copied the request's requirement block
after its answer on both attempts, and the operator-voice check vetoed the
copied rule "do not ... tell anyone to go ahead". The raw response below is the
one that run recorded.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.acceptance_directives import ACCEPTANCE_DIRECTIVES_HEADER
from omnimarket.delegation.deliverable_extraction import (
    ModelDeliverableContract,
    extract_deliverable,
    resolve_task_class_deliverable_contract,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.operator_voice_check import (
    check_operator_voice,
)

pytestmark = pytest.mark.unit

_ANSWER = (
    "A calendar app requires the ability to manage events, which includes "
    "creating, editing, and deleting them. It must display dates and times "
    "clearly. The app needs to provide reminders for upcoming events."
)
_ECHO = (
    f"{ACCEPTANCE_DIRECTIVES_HEADER}\n"
    "*   Use only numbers that appear in the input. Do not count, add up or "
    "derive new numbers; if a derived number is essential, write (derived) "
    "right after it.\n"
    "*   Do not approve, consent to, authorize or tell anyone to go ahead or "
    "proceed unless the input already holds that grant. Report a grant the "
    "input holds as the input's own, and quote a refusal as a quotation."
)
_PROMPT = "explain what a calendar app needs"


def _contract() -> ModelDeliverableContract:
    return resolve_task_class_deliverable_contract("document", None)


def test_the_recorded_c29_response_extracts_to_the_answer_alone() -> None:
    raw = f"### ANSWER\n{_ANSWER}\n\n{_ECHO}"

    extracted = extract_deliverable(raw, _contract())

    assert extracted.deliverable == _ANSWER
    assert extracted.refusal is None
    assert extracted.echoed_directive_chars == len(_ECHO)
    assert extracted.raw_chars == len(raw)


def test_the_operator_voice_check_passes_the_extracted_answer() -> None:
    raw = f"### ANSWER\n{_ANSWER}\n\n{_ECHO}"

    extracted = extract_deliverable(raw, _contract())

    assert check_operator_voice(extracted.deliverable, _PROMPT) == (None, True)


@pytest.mark.parametrize(
    "header",
    [
        ACCEPTANCE_DIRECTIVES_HEADER,
        f"**{ACCEPTANCE_DIRECTIVES_HEADER}**",
        f"### {ACCEPTANCE_DIRECTIVES_HEADER.rstrip(':')}",
    ],
)
def test_a_decorated_header_still_reads_as_the_echo(header: str) -> None:
    raw = f"### ANSWER\n{_ANSWER}\n\n{header}\n- Use only numbers in the input.\n"

    assert extract_deliverable(raw, _contract()).deliverable == _ANSWER


def test_a_header_followed_by_prose_is_left_in_the_deliverable() -> None:
    tail = f"{ACCEPTANCE_DIRECTIVES_HEADER}\n- one rule\nThen the answer goes on."
    raw = f"### ANSWER\n{_ANSWER}\n\n{tail}"

    extracted = extract_deliverable(raw, _contract())

    assert extracted.deliverable == f"{_ANSWER}\n\n{tail}"
    assert extracted.echoed_directive_chars == 0


def test_an_answer_without_an_echo_is_unchanged() -> None:
    raw = f"### ANSWER\n{_ANSWER}\n"

    extracted = extract_deliverable(raw, _contract())

    assert extracted.deliverable == f"{_ANSWER}\n"
    assert extracted.echoed_directive_chars == 0


def test_the_echo_leaves_the_share_denominator() -> None:
    preamble = "x" * 40
    raw = f"{preamble}\n### ANSWER\n{_ANSWER}\n\n{_ECHO}"

    extracted = extract_deliverable(raw, _contract())

    assert extracted.refusal is None
    # Measured against the whole raw text the cut answer would sit under the floor.
    assert len(extracted.deliverable) / len(raw) < _contract().min_deliverable_share


_QUOTED_DRAFT = (
    "A calendar app requires functionality to manage events, including "
    "creating, editing, and deleting them. Data synchronization across devices "
    "is a common requirement.\n\n"
    'The input states: "Do not approve, consent to, authorize or tell anyone to '
    "go ahead or proceed unless the input already holds that grant. Report a "
    "grant the input holds as the input's own, and quote a refusal as a "
    'quotation."'
)


def test_a_quoted_copy_of_the_check_directive_is_not_a_grant() -> None:
    # The draft a by-hand C29 run recorded on both attempts (2026-12-08T14:18Z).
    assert check_operator_voice(_QUOTED_DRAFT, _PROMPT) == (None, True)


def test_a_reflowed_partial_quote_of_the_directive_is_not_a_grant() -> None:
    draft = (
        "Events need reminders. Rule followed: do not approve, consent to,\n"
        "authorize or tell anyone to go ahead or proceed unless the input\n"
        "already holds that grant."
    )

    assert check_operator_voice(draft, _PROMPT) == (None, True)


def test_a_grant_of_the_draft_own_is_still_vetoed() -> None:
    draft = f"{_QUOTED_DRAFT}\nYou can go ahead and ship it."

    reason, evaluated = check_operator_voice(draft, _PROMPT)

    assert evaluated
    assert reason is not None
    assert '"go ahead"' in reason


def test_a_quote_with_an_added_comma_is_not_a_grant() -> None:
    draft = (
        "Events need reminders.\n* Do not approve, consent to, authorize, or tell "
        "anyone to go ahead, or proceed unless the input already holds that grant"
    )

    assert check_operator_voice(draft, _PROMPT) == (None, True)
