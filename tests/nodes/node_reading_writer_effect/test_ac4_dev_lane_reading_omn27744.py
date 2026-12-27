# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded dev-lane reading of the owner escalation, held against this node's contract (OMN-27744).

The fixture holds ledger rows the hourly run on the dev lane appended. A hosted runner cannot read that ledger, so these
tests read the record: they do not observe the running system again. Each row's ``req=`` is the node's request id for
its key and addressee, so the rows are tied to the code and not only to their own text.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_reading_writer_effect.handlers.escalation_addressee import (
    escalation_request_id,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "omn27744_ac4_dev_lane_owner_msgs.txt"
CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_reading_writer_effect/contract.yaml"
)
WINDOWS = ("2026-12-24T17", "2026-12-24T18")
DEAD = "orchestrator"


def _live_lane() -> str:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return str(contract["owner_escalation"]["to"])


def _rows() -> list[dict[str, str]]:
    rows = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line:
            continue
        stamp, row_type, *cells = line.split(" | ")
        row = dict(cell.split("=", 1) for cell in cells if "=" in cell.split(" ")[0])
        rows.append({**row, "stamp": stamp, "type": row_type})
    return rows


def _count(window: str, to: str) -> int:
    return sum(
        row["stamp"].startswith(window)
        and row["type"] == "MSG"
        and row["from"] == "reading-writer"
        and row["to"] == to
        for row in _rows()
    )


@pytest.mark.parametrize("window", WINDOWS)
def test_recorded_window_addresses_the_live_lane_only(window: str) -> None:
    live = _live_lane()
    assert live != DEAD
    assert _count(window, live) == 1
    assert _count(window, DEAD) == 0


def test_recorded_rows_carry_the_node_request_id_for_the_live_lane() -> None:
    live_rows = [row for row in _rows() if row["stamp"].startswith(WINDOWS)]
    assert len(live_rows) == len(WINDOWS)
    for row in live_rows:
        assert row["req"] == escalation_request_id(row["key"], _live_lane())


def test_the_dead_addressee_count_can_be_non_zero() -> None:
    assert _count("2026-12-16T18", DEAD) == 1
