# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The first provable criterion stands first in the site brief (OMN-28116)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.queue_backfill import criteria_fingerprint
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)

pytestmark = pytest.mark.unit

SITE = "omnimarket@dev:src/omnimarket/__init__.py"


def ticket(
    tid: str, criteria: list[str], unprovable: list[str] | None = None
) -> dict[str, Any]:
    return {
        "id": tid,
        "title": f"title {tid}",
        "state": "Backlog",
        "criteria": criteria,
        "unprovable": unprovable or [],
        "fix_site": SITE,
    }


def run(**kw: Any) -> Any:
    return HandlerQueueBackfill().handle(ModelQueueBackfillRequest(**kw))


def test_first_provable_criterion_named_not_first_when_unprovable() -> None:
    result = run(
        sprint_tickets=[
            ticket(
                "OMN-1",
                [
                    "AC1: integrated thing falsifier: it is not integrated",
                    "AC2: real thing falsifier: it does not work",
                ],
                unprovable=["AC1"],
            )
        ]
    )
    assert len(result.lines) == 1
    first_lines = [line for line in result.lines[0].brief if line.startswith("First:")]
    assert first_lines == [
        "First: AC2. Its check must be red before the change and green after it: it does not work"
    ]


def test_capital_falsifier_is_found() -> None:
    result = run(
        sprint_tickets=[
            ticket("OMN-1", ["AC1: real thing Falsifier: it does not work"])
        ]
    )
    assert len(result.lines) == 1
    assert any(
        line.startswith("First: AC1.") and "it does not work" in line
        for line in result.lines[0].brief
    )


def test_only_unprovable_criteria_writes_no_first_line() -> None:
    result = run(
        sprint_tickets=[
            ticket(
                "OMN-1",
                [
                    "AC1: integrated thing falsifier: it is not integrated",
                    "AC2: real thing with no falsifier",
                ],
                unprovable=["AC1"],
            )
        ]
    )
    assert len(result.lines) == 1
    assert not any(line.startswith("First:") for line in result.lines[0].brief)


def test_tracker_reading_brief_holds_no_first_line() -> None:
    result = run(
        tracker_rows=[
            {
                "row_id": "r1",
                "label": "STALLED",
                "prs_terminal": True,
                "ticket": ticket(
                    "OMN-1", ["AC1: real thing falsifier: it does not work"]
                ),
            }
        ]
    )
    assert len(result.lines) == 1
    assert not any(line.startswith("First:") for line in result.lines[0].brief)


def test_first_provable_criterion_skips_integrated_and_unprovable() -> None:
    result = run(
        sprint_tickets=[
            ticket(
                "OMN-1",
                [
                    "AC1: integrated thing falsifier: it is not integrated",
                    "AC2: real thing falsifier: it does not work",
                    "AC3: provable thing falsifier: it does not work",
                ],
                unprovable=["AC2"],
            )
        ]
    )
    assert len(result.lines) == 1
    first_lines = [line for line in result.lines[0].brief if line.startswith("First:")]
    assert first_lines == [
        "First: AC3. Its check must be red before the change and green after it: it does not work"
    ]


@pytest.mark.parametrize("needs_split", [True, False])
def test_an_answered_tracker_row_stays_open_while_its_last_job_needs_a_split(
    needs_split: bool,
) -> None:
    criteria = ["AC1: real thing falsifier: it does not work"]
    result = run(
        tracker_rows=[
            {
                "row_id": "r1",
                "label": "STALLED",
                "prs_terminal": True,
                "reading_answer": "done",
                "ticket": {
                    **ticket("OMN-1", criteria),
                    "ended_jobs": [
                        {
                            "lane": "q-tracker-omn-1",
                            "ended_at": "2026-01-01T00:00:00Z",
                            "changed_nothing": False,
                            "needs_split": needs_split,
                            "criteria_fingerprint": criteria_fingerprint(criteria),
                        }
                    ],
                },
            }
        ]
    )
    assert result.lines == []
    assert [s.reason for s in result.skipped] == (
        ["needs-split"] if needs_split else []
    )
    assert result.printed_lines == (
        [] if needs_split else ["CLOSE-ROW r1 OMN-1 read-answered"]
    )
