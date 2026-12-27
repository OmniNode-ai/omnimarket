# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""A source about one ticket is read whole (OMN-20492 AC5).

A worker's brief often names its ticket on one line and writes the state on
another. With no report header, each line was its own unit, so a true claim about
the ticket was refused.
"""

from __future__ import annotations

import pytest

from omnimarket.delegation.content_grounding import (
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)

pytestmark = pytest.mark.unit


def _ungrounded(content: str, source: str) -> list[str]:
    verdict = evaluate_claim_grounding(
        content=content,
        grounding_source=source,
        policy=resolve_claim_grounding_policy(),
    )
    assert verdict.evaluated is True
    assert verdict.checked_count > 0
    return [claim.group for claim in verdict.ungrounded]


@pytest.mark.parametrize(
    "source",
    [
        "ticket: OMN-111\nThe change merged this morning.",
        "ticket: OMN-111\nbranch: omn-111-fix\ncontracts/OMN-111.yaml\nmerged.",
        "The change merged.\nIt is for OMN-111, and OMN-111 only.",
    ],
)
def test_sole_ticket_claim_is_checked_against_the_whole_source(source: str) -> None:
    assert _ungrounded("OMN-111 is merged.", source) == []


def test_two_ticket_ids_with_the_state_on_the_other_row_still_refuses() -> None:
    source = "OMN-111: the parser change.\nOMN-222: merged."

    assert _ungrounded("OMN-111 is merged.", source) == ["completed"]


def test_a_second_ticket_id_inside_a_path_keeps_rows_apart() -> None:
    source = "OMN-111: the parser change.\nsee contracts/OMN-222.yaml, merged."

    assert _ungrounded("OMN-111 is merged.", source) == ["completed"]


def test_a_source_with_a_section_header_keeps_its_units() -> None:
    source = "OMN-111: the parser change.\n=== other report\nIt merged."

    assert _ungrounded("OMN-111 is merged.", source) == ["completed"]


def test_a_state_absent_from_the_whole_source_still_refuses() -> None:
    source = "ticket: OMN-111\nThe change merged this morning."

    assert _ungrounded("OMN-111 is blocked.", source) == ["blocked"]


def test_a_claim_about_another_identifier_is_not_widened() -> None:
    source = "OMN-111 follows #42.\nThe change merged."

    assert _ungrounded("#42 is merged.", source) == ["completed"]
