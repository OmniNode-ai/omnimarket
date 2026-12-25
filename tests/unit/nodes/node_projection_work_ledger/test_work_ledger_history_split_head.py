# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows before the row grammar at the head of an archive split are imported (OMN-21947, AC5).

The oldest splits open with ``- <date>T<time> (`lane`): text`` bullets and bare date lines, written
before the ``<stamp> | TYPE`` grammar. A reader that starts at the first grammar row drops them, so
the database's earliest row is days later than the history's.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.model_work_ledger_accepted_row import (
    EnumAcceptedRowSource,
    ModelAcceptedRowEvent,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_files import (
    read_ledger_history,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
    plan_history_import,
    slice_plan,
)
from omnimarket.nodes.node_work_ledger_accepted_row_relay_effect.handlers.handler_work_ledger_accepted_row_relay import (
    bootstrap_order_key,
)

pytestmark = pytest.mark.unit

GRAMMAR_ROW = "2026-07-16T07:22:30Z | STATUS | lane=a | first grammar row"
SPLIT = """# archive

**Source:** covering `2026-07-10T17:0xZ` -> `2026-08-28`.

---

## §5 Action Log — archived rows

- 2026-07-10T17:0xZ (`S-A`): Ledger created
  wrapped continuation of the first bullet
- 2026-07-10T~16:0x-16:4xZ (`S-A`): dispatched lanes
| OMN-1 | a table line of the bullet above |
2026-07-13T11:47Z (`Codex`): a bare date line
- 2026-07-13T12:00:30-04:00 (`Codex`): an offset stamp
- 2026-07-14T (`Codex`): a date with no time
"""


def _ledger(tmp_path: Path, split_tail: str = GRAMMAR_ROW) -> tuple[Path, Path]:
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "ROLLING_WORK_LEDGER_2026-08-29-split.md").write_text(
        SPLIT + split_tail + "\n", encoding="utf-8"
    )
    live = tmp_path / "live.md"
    live.write_text(
        "header\n- 2026-07-01T00:00:00Z a header line of the live file\n"
        "2026-09-01T00:00:00Z | STATUS | lane=b | live row\n",
        encoding="utf-8",
    )
    return live, archive


def test_split_head_rows_are_planned_with_their_stamps(tmp_path: Path) -> None:
    live, archive = _ledger(tmp_path)
    plan = plan_history_import(read_ledger_history(live, archive))
    stamps = [row.row_ts for row in plan.rows]
    assert stamps[:5] == [
        datetime(2026, 7, 10, 17, 0, tzinfo=UTC),
        datetime(2026, 7, 10, 16, 0, tzinfo=UTC),
        datetime(2026, 7, 13, 11, 47, tzinfo=UTC),
        datetime(2026, 7, 13, 16, 0, 30, tzinfo=UTC),
        datetime(2026, 7, 14, 0, 0, tzinfo=UTC),
    ]
    assert plan.oldest_row_ts == datetime(2026, 7, 10, 17, 0, tzinfo=UTC)
    assert plan.rows[0].raw_row.endswith("wrapped continuation of the first bullet")
    assert "a table line" in plan.rows[1].raw_row
    assert all(row.log_only and row.row_type == "LEGACY" for row in plan.rows[:5])
    assert not any("header line of the live file" in r.raw_row for r in plan.rows)


def test_split_head_rows_do_not_renumber_grammar_rows(tmp_path: Path) -> None:
    """Rows already stored keep their ordinal, so the head counts up to zero before them."""
    live, archive = _ledger(tmp_path)
    plan = plan_history_import(read_ledger_history(live, archive))
    assert [row.legacy_ordinal for row in plan.rows] == [-4, -3, -2, -1, 0, 1, 2]
    assert plan.rows[5].raw_row == GRAMMAR_ROW


def test_split_head_rows_fall_in_their_day_slice(tmp_path: Path) -> None:
    live, archive = _ledger(tmp_path)
    plan = slice_plan(
        plan_history_import(read_ledger_history(live, archive)),
        datetime(2026, 7, 10, tzinfo=UTC),
        datetime(2026, 7, 11, tzinfo=UTC),
    )
    assert [row.legacy_ordinal for row in plan.rows] == [-4, -3]


def test_split_head_stops_at_a_rolled_block_header(tmp_path: Path) -> None:
    live, archive = _ledger(
        tmp_path, "\n## Rolled from live.md at 2026-09-01T00:00:00Z -- 1 rows\n"
    )
    plan = plan_history_import(read_ledger_history(live, archive))
    assert not any("Rolled from" in row.raw_row for row in plan.rows)


def test_split_head_rows_travel_the_bootstrap_first(tmp_path: Path) -> None:
    """An ordinal of 0 or below is a valid accepted-row ordinal and sorts first."""
    live, archive = _ledger(tmp_path)
    plan = plan_history_import(read_ledger_history(live, archive))
    events = [
        ModelAcceptedRowEvent(
            ledger_id=row.ledger_id,
            row_id=row.row_id,
            raw_row=row.raw_row,
            source=EnumAcceptedRowSource.BOOTSTRAP,
            legacy_ordinal=row.legacy_ordinal,
        )
        for row in reversed(plan.rows)
    ]
    ordered = sorted(events, key=bootstrap_order_key)
    assert [e.row_id for e in ordered] == [row.row_id for row in plan.rows]
