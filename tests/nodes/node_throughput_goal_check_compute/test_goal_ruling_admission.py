# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal check's admission check: every goal RULING row needs an admission entry (OMN-18255).

``handler_goal_ruling_admission`` is pure: it is handed the ledger text and the goal rule's ``ticket_roots``
as the settings store holds them. It prints one ``MISSING goal-ruling-unadmitted`` line per ``RULING`` row
carrying the typed cell ``kind=goal`` whose ``ticket=`` cell is not a root, so a goal ruling can never again
sit with every change of its tickets kept out as unlisted. An input it could not read never prints as
fine: an empty ledger, empty roots, or a goal RULING row with no ticket cell print ``UNKNOWN``.

Every test that expects no MISSING line also asserts the positive control: the same ledger with the
root removed prints the line, so a check that prints nothing at all cannot pass.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_throughput_goal_check_compute.handlers.handler_goal_ruling_admission import (
    HandlerGoalRulingAdmission,
)
from omnimarket.nodes.node_throughput_goal_check_compute.models.model_goal_ruling_admission import (
    ModelGoalRulingAdmissionRequest,
)

pytestmark = pytest.mark.unit

LEDGER = "\n".join(
    [
        "2026-11-05T12:36:07Z | RULING | lane=orchestrator | ticket=OMN-19998 | kind=goal | an admitted goal",
        "2026-12-13T03:34:29Z | RULING | lane=orchestrator | ticket=OMN-17530 | kind=goal | the lab kubernetes goal",
        "2026-12-13T04:00:00Z | RULING | lane=orchestrator | ticket=OMN-30000 | kind=process | not a goal",
        "2026-12-13T04:10:00Z | MSG | to=operator | ticket=OMN-30001 | kind=goal | a message, not a ruling",
        "2026-12-13T04:20:00Z | RULING | lane=orchestrator | ticket=OMN-30002 | kind=goals | a near miss",
    ]
)
MISSING = (
    "MISSING goal-ruling-unadmitted | ruling=2026-12-13T03:34:29Z ticket=OMN-17530"
)


def _check(roots: list[str], ledger: str = LEDGER) -> list[str]:
    return list(
        HandlerGoalRulingAdmission()
        .handle(ModelGoalRulingAdmissionRequest(ledger_text=ledger, ticket_roots=roots))
        .lines
    )


def test_goal_ruling_without_a_root_prints_one_missing_line() -> None:
    assert _check(["OMN-19998"]) == [MISSING]


def test_every_goal_ruling_admitted_prints_nothing() -> None:
    assert _check(["OMN-19998", "OMN-17530"]) == []
    assert _check(["OMN-19998"]) == [MISSING]  # positive control


def test_only_the_typed_goal_ruling_cell_counts() -> None:
    # OMN-30000 (kind=process), OMN-30001 (a MSG) and OMN-30002 (kind=goals) are never read as goal rulings.
    assert _check([]) == [
        "UNKNOWN goal-ruling-unadmitted | the goal rule holds no ticket roots, so no admission was judged"
    ]
    lines = _check(["OMN-1"])
    assert [ln for ln in lines if "OMN-3000" in ln] == []
    assert len(lines) == 2


def test_goal_ruling_with_no_ticket_cell_is_unknown() -> None:
    ledger = "2026-12-13T05:00:00Z | RULING | lane=orchestrator | kind=goal | no ticket"
    assert _check(["OMN-1"], ledger) == [
        "UNKNOWN goal-ruling-unadmitted | goal RULING 2026-12-13T05:00:00Z names no ticket= cell, so its admission cannot be judged"
    ]


def test_empty_ledger_is_unknown_and_no_goal_ruling_is_a_note() -> None:
    assert _check(["OMN-1"], "")[0].startswith("UNKNOWN goal-ruling-unadmitted")
    note = _check(["OMN-1"], "2026-12-13T05:00:00Z | MSG | to=x | text")
    assert note == ["NOTE goal-ruling-unadmitted | no goal RULING row on the ledger"]
