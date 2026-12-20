# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue backfill compute derives a line for WAITING rows with no live owner.

Exemplar: tests/test_queue_backfill_compute.py. Fixture: row_a404_waiting_no_owner.json.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[2] / "fixtures" / "queue_backfill"


def ticket(tid: str, state: str = "Backlog", **kw: Any) -> dict[str, Any]:
    return {"id": tid, "title": f"title {tid}", "state": state, **kw}


def run(**kw: Any) -> Any:
    return HandlerQueueBackfill().handle(ModelQueueBackfillRequest(**kw))


def tracker_row(
    row_id: str, label: str, tid: str, state: str = "Backlog", **kw: Any
) -> dict[str, Any]:
    return {
        "row_id": row_id,
        "label": label,
        "ticket": ticket(
            tid,
            state,
            repo="omnimarket",
            fix_site="omnimarket@dev:src/omnimarket/x.py",
            criteria=["AC1: x"],
        ),
        "next_step": f"next step of {row_id}",
        **kw,
    }


def test_waiting_no_live_owner_derived_with_two_readings() -> None:
    result = run(
        tracker_rows=[
            tracker_row(
                "R1",
                "WAITING",
                "OMN-1001",
                owner_readings=["no live owner", "no live owner"],
            ),
        ]
    )
    assert [line.lane for line in result.lines] == ["q-tracker-omn-1001"]
    assert result.lines[0].source == "tracker"
    assert "WAITING with no live owner in two readings" in result.lines[0].text
    assert "R1" in result.lines[0].text
    assert "next step of R1" in result.lines[0].text
    assert result.queue_empty_line is None
    assert result.skipped == []


def test_waiting_no_live_owner_open_pr_skipped() -> None:
    result = run(
        tracker_rows=[
            tracker_row(
                "R1",
                "WAITING",
                "OMN-1001",
                owner_readings=["no live owner", "no live owner"],
                has_open_pr=True,
            ),
        ],
    )
    assert result.lines == []
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-1001", "has-open-pr")
    ]


def test_waiting_release_no_live_owner_skipped() -> None:
    result = run(
        tracker_rows=[
            tracker_row(
                "R1",
                "WAITING-RELEASE",
                "OMN-1001",
                owner_readings=["no live owner", "no live owner"],
            ),
        ]
    )
    assert result.lines == []


def test_waiting_on_deploy_no_live_owner_skipped() -> None:
    result = run(
        tracker_rows=[
            tracker_row(
                "R1",
                "WAITING-ON-DEPLOY",
                "OMN-1001",
                owner_readings=["no live owner", "no live owner"],
            ),
        ]
    )
    assert result.lines == []


def test_waiting_no_live_owner_live_owner_newest_skipped() -> None:
    result = run(
        tracker_rows=[
            tracker_row(
                "R1",
                "WAITING",
                "OMN-1001",
                owner_readings=["no live owner", "dev@omnimarket"],
            ),
        ]
    )
    assert result.lines == []


def test_waiting_no_live_owner_one_reading_no_line() -> None:
    result = run(
        tracker_rows=[
            tracker_row(
                "R1",
                "WAITING",
                "OMN-1001",
                owner_readings=["no live owner"],
            ),
        ]
    )
    assert result.lines == []


def test_a404_waiting_no_owner_fixture_derives_one_line() -> None:
    data = json.loads((FIXTURES / "row_a404_waiting_no_owner.json").read_text())
    owner_readings = [r["owner"] for r in data["readings"]]
    result = run(
        tracker_rows=[
            tracker_row(
                data["row_id"],
                data["label"],
                "OMN-4040",
                owner_readings=owner_readings,
            ),
        ]
    )
    assert [line.lane for line in result.lines] == ["q-tracker-omn-4040"]
    assert result.lines[0].source == "tracker"
    assert "WAITING with no live owner in two readings" in result.lines[0].text
    assert "A404" in result.lines[0].text
    assert result.queue_empty_line is None
    assert result.skipped == []
