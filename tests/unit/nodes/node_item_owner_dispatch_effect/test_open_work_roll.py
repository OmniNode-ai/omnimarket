# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Open-work roll (OMN-25981): due rows with a healthy owner roll, the rest print as unowned items."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_open_work_roll_compute import (
    HandlerOpenWorkRoll,
    ModelOpenWorkRollRequest,
    ModelOpenWorkRollResult,
)
from omnimarket.nodes.node_open_work_roll_compute.models import (
    EnumPrState,
    ModelLaneSighting,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-16T02:00:00Z"
DUE = "2026-12-16T01:40Z"

TABLE = f"""# Open work

## Open

| Item | Owner | Next check | Notes |
|---|---|---|---|
| live work | lane-live-0100 | {DUE} | building [checked 01:00Z old read] |
| ended work | lane-ended-0100 | {DUE} | stopped |
| unread work | landing-controller | {DUE} | owns omnimarket#9001 |
| merged work | landing-controller | {DUE} | owns omnimarket#9002 |
| dateless work | lane-live-0100 | when ready | waiting |
| closed work | lane-live-0100 | {DUE} | DONE |
| future work | lane-live-0100 | 2026-12-16T04:00Z | later |

## Closed

| Item | Owner | Next check | Notes |
|---|---|---|---|
| old work | lane-old-0100 | 2026-12-01T00:00Z | DONE |
"""

LEDGER = (
    "2026-12-16T01:00:00Z | CLAIM | lane=lane-live-0100 | ticket=OMN-1 | started",
    "2026-12-16T01:50:00Z | STATUS | lane=lane-live-0100 | working",
    "2026-12-16T01:00:00Z | CLAIM | lane=lane-ended-0100 | ticket=OMN-2 | started",
    "2026-12-16T01:30:00Z | TERMINAL | lane=lane-ended-0100 | ticket=OMN-2 | outcome=done",
)


def _run(
    table: str = TABLE,
    *,
    ledger: tuple[str, ...] = LEDGER,
    receipts: tuple[ModelLaneSighting, ...] = (),
    prs: dict[str, EnumPrState] | None = None,
    now: str = NOW,
) -> ModelOpenWorkRollResult:
    return HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=table,
            ledger_rows=ledger,
            lane_sightings=receipts,
            pr_states=prs
            if prs is not None
            else {"omnimarket#9002": EnumPrState.MERGED},
            now=now,
        )
    )


def _row(text: str, item: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(f"| {item} "))


def test_open_work_roll_live_lane_rolled_stamp_replaced_unowned_reading() -> None:
    result = _run()
    row = _row(result.table_text, "live work")
    assert "2026-12-16T03:00Z" in row
    assert DUE not in row
    assert row.count("[checked") == 1
    assert "01:00Z old read" not in row
    assert row.rstrip().endswith("] |")
    for item in ("ended work", "unread work", "merged work", "dateless work"):
        assert _row(result.table_text, item) == _row(TABLE, item)
    assert result.rolled == ("live work",)


def test_open_work_roll_ended_lane_is_unowned_reading() -> None:
    result = _run()
    assert [
        (u.row_ref, u.owner) for u in result.unowned if u.row_ref == "ended work"
    ] == [("ended work", "lane-ended-0100")]


def test_open_work_roll_unread_owner_unchanged_unowned_reading() -> None:
    result = _run()
    assert [u.row_ref for u in result.unread] == ["unread work"]
    assert result.unread[0].reason
    assert _row(result.table_text, "unread work") == _row(TABLE, "unread work")
    assert any(line.startswith("UNREAD") for line in result.lines)


def test_open_work_roll_merged_pr_is_unowned_reading() -> None:
    result = _run()
    assert "merged work" in [u.row_ref for u in result.unowned]


def test_open_work_roll_no_date_and_closed_marker_unowned_reading() -> None:
    result = _run()
    assert result.no_date == ("dateless work", "closed work")
    listed = {u.row_ref for u in result.unowned} | {u.row_ref for u in result.unread}
    assert "future work" not in listed | set(result.rolled) | set(result.no_date)
    assert _row(result.table_text, "future work") == _row(TABLE, "future work")


def test_open_work_roll_unreadable_ledger_never_rolls_unowned_reading() -> None:
    result = HandlerOpenWorkRoll().handle(
        ModelOpenWorkRollRequest(
            table_text=TABLE, ledger_unread_reason="ledger read timed out", now=NOW
        )
    )
    assert result.rolled == ()
    assert "live work" in [u.row_ref for u in result.unread]


def test_open_work_roll_count_line_one_owner_per_item() -> None:
    result = _run()
    assert result.count_line == "rolled=1 printed=4 unread=1"
    assert result.lines[-1] == result.count_line
    again = _run(result.table_text, now="2026-12-16T02:10:00Z")
    assert again.rolled == ()
    assert again.table_text == result.table_text


def test_open_work_roll_park_and_running_receipt_one_owner_per_item() -> None:
    table = TABLE.replace(
        "| ended work | lane-ended-0100 |", "| ended work | operator-park 2026-12-20 |"
    ).replace("| stopped |", "| parked |")
    receipts = (ModelLaneSighting(lane="lane-live-0100", at="2026-12-16T01:55:00Z"),)
    result = _run(table, ledger=LEDGER[:1], receipts=receipts)
    assert "live work" in result.rolled
    assert "ended work" in result.rolled
    assert "2026-12-20T00:00Z" in _row(result.table_text, "ended work")


def test_node_open_work_roll_compute_contract_publishes_completed_topic() -> None:
    """node_open_work_roll_compute declares its one terminal topic in contract.yaml."""
    from pathlib import Path

    import yaml

    import omnimarket.nodes.node_open_work_roll_compute as node_pkg

    contract = yaml.safe_load(
        (Path(node_pkg.__file__).parent / "contract.yaml").read_text()
    )
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.open-work-roll-completed.v1"
    ]
    assert (
        contract["terminal_event"] == "onex.evt.omnimarket.open-work-roll-completed.v1"
    )
