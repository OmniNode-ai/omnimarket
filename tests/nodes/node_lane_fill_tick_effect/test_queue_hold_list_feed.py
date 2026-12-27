# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27720 AC10: the lab fill's backfill writes no line of a held ticket under a name its entry does not allow."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.models.queue_backfill import ModelQueueBackfillRequest
from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_hold_list_door import (
    ENTRY,
    _declare,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue, _Lab
from tests.nodes.node_lane_fill_tick_effect.test_open_change_lines_omn28003 import (
    _change,
    _head,
    _lab,
    _stored,
    home,
)

pytestmark = pytest.mark.unit

__all__ = ["home"]

FACT = {
    "id": "OMN-9001",
    "title": "t",
    "repo": "omnimarket",
    "fix_site": "omnimarket@dev:src/omnimarket/__init__.py",
    "criteria": ["AC1: the change does its thing -- falsifier: pytest"],
}


@pytest.mark.parametrize(
    ("prefix", "lanes"), [("q-driver-", []), ("q-sprint-", ["q-sprint-omn-9001"])]
)
def test_queue_hold_list_compute_keeps_a_held_ticket_to_its_prefix(
    prefix: str, lanes: list[str]
) -> None:
    result = HandlerQueueBackfill().handle(
        ModelQueueBackfillRequest.model_validate(
            {"sprint_tickets": [FACT], "holds": [{**ENTRY, "lane_prefix": prefix}]}
        )
    )
    assert [line.lane for line in result.lines] == lanes
    if not lanes:
        [skipped] = result.skipped
        assert skipped.reason == "queue-hold"
        for said in ("OMN-9001", "q-driver-", ENTRY["reason"], ENTRY["end_condition"]):
            assert said in skipped.detail


def test_queue_hold_list_floor_backfill_stores_no_held_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _declare(monkeypatch, ENTRY)
    lab = _Lab(tmp_path, [_issue(9001), _issue(9002)])
    assert lab.run() == 0
    assert lab.lanes() == ["q-sprint-omn-9002"]
    assert any(
        "queue-hold" in line and "q-driver-" in line
        for line in lab.kept()["floor"]["skipped_lines"]
    )


@pytest.mark.parametrize(("prefix", "stored"), [("q-driver-", 0), ("q-pr-", 1)])
def test_queue_hold_list_open_change_backfill_keeps_a_held_ticket_to_its_prefix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    home: Path,
    prefix: str,
    stored: int,
) -> None:
    _declare(monkeypatch, {**ENTRY, "lane_prefix": prefix})
    change = _change(1, _head(home, "OMN-9001"), ticket="OMN-9001")
    lab = _lab(tmp_path, home, [_issue(9001)], [change])
    assert lab.run() == 0
    assert len(_stored(lab)) == stored
