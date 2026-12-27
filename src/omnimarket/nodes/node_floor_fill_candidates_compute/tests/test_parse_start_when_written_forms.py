# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``Start when:`` lines as tickets write them: a floor suffix, an M0 status note and a markdown ticket link.

The lines keep the wording of real tickets; ticket ids and link targets are placeholders.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_floor_fill_candidates_compute.handlers.start_criterion import (
    parse_start_when,
)

pytestmark = pytest.mark.unit

_NOTE = "(plan section 12; NOT PASS in the plan at head d05f1931 and no PASS row on the ledger)"
_LINK = "[TCK-3](https://example.invalid/issue/TCK-3)"


@pytest.mark.parametrize(
    ("text", "labels"),
    [
        ("Start when: piece 13 reads WORKING on the floor", ["piece 13 WORKING"]),
        (
            "Start when: piece 15 reads WORKING on the floor (it does)",
            ["piece 15 WORKING"],
        ),
        (f"Start when: M0 reads PASS {_NOTE}", ["M0 PASS"]),
        (
            f"Start when: M0 reads PASS {_NOTE} and piece 6 reads WORKING",
            ["M0 PASS", "piece 6 WORKING"],
        ),
        (
            f"Start when: piece 7 reads WORKING and M0 reads PASS {_NOTE}",
            ["piece 7 WORKING", "M0 PASS"],
        ),
        (
            f"Start when: piece 1 reads WORKING on the floor and {_LINK} (the graph's counting corrected) is merged",
            ["piece 1 WORKING", "TCK-3 merged"],
        ),
    ],
)
def test_parse_start_when_line_reads_the_forms_tickets_write(
    text: str, labels: list[str]
) -> None:
    parse = parse_start_when(text)
    assert parse.unparseable_cause == ""
    assert [p.label() for p in parse.prerequisites] == labels


@pytest.mark.parametrize(
    "text",
    [
        "Start when: piece 13 reads WORKING on the floor and the restore rule reads true",
        "Start when: piece 4 is built on the running system (its reading is in the floor)",
        f"Start when: M0 reads PASS {_NOTE} and the gate store suite (7b) merged",
        "Start when: M0 reads PASS (and piece 2 reads WORKING on a lab host)",
        "Start when: piece 2 reads WORKING " + _NOTE,
        "Start when: piece 2 reads WORKING on the floor host",
    ],
)
def test_parse_start_when_line_keeps_an_unread_condition_refused(text: str) -> None:
    parse = parse_start_when(text)
    assert parse.prerequisites == ()
    assert parse.unparseable_cause.startswith("cannot read ")
