# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A row that reaches the record late still reaches the mirror, once (OMN-28310).

On 2026-12-24 the fill node's mirror lacked 64 of 5218 rows: the tick resumed from the newest row stamp it
had appended and re-read only ``overlap_seconds`` behind it, so a row arriving later with an older stamp was
never read. The tick resumes on the order rows reached the record instead.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.handler_work_ledger_host_mirror import (
    HandlerWorkLedgerHostMirror,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.models.model_work_ledger_host_mirror import (
    EnumHostMirrorStatus,
    ModelHostMirrorRequest,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.protocols import (
    LedgerReadTimeoutError,
    ModelLedgerRow,
    ModelLedgerRowsPage,
)

pytestmark = pytest.mark.unit

NOON = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
OVERLAP = 600


def _row(ident: str, stamp: datetime) -> ModelLedgerRow:
    return ModelLedgerRow(
        row_id=ident,
        row_ts=stamp,
        raw_row=f"{stamp:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane=t | {ident}",
    )


class Record:
    """The record of ledger rows: each row has a stamp and the time it arrived."""

    def __init__(self) -> None:
        self.held: list[tuple[ModelLedgerRow, datetime]] = []
        self.asked: list[datetime | None] = []
        # A read node from before the arrival filter never answers a request that names it.
        self.knows_arrival = True

    def add(self, ident: str, *, stamp: datetime, arrived: datetime) -> None:
        self.held.append((_row(ident, stamp), arrived))

    def read_rows(
        self,
        *,
        since: datetime,
        cursor: str | None,
        page_size: int,
        timeout_seconds: float | None = None,
        arrived_since: datetime | None = None,
    ) -> ModelLedgerRowsPage:
        self.asked.append(arrived_since)
        if arrived_since is not None and not self.knows_arrival:
            raise LedgerReadTimeoutError("Work-ledger read refused (TimeoutError)")
        rows = sorted(
            (
                row
                for row, arrived in self.held
                if row.row_ts >= since
                and (arrived_since is None or arrived >= arrived_since)
            ),
            key=lambda row: (row.row_ts, row.row_id),
        )
        start = int(cursor or 0)
        return ModelLedgerRowsPage(
            rows=tuple(rows[start : start + page_size]),
            next_cursor=str(start + page_size)
            if start + page_size < len(rows)
            else None,
            record_newest_row_ts=max((r.row_ts for r, _ in self.held), default=None),
        )


def _tick(
    tmp_path: Path, record: Record, now: datetime, **kw: object
) -> tuple[EnumHostMirrorStatus, int]:
    fields: dict[str, object] = {
        "mirror_path": tmp_path / "mirror.md",
        "state_path": tmp_path / "state.json",
        "now": now,
        "window_seconds": 86400,
        "overlap_seconds": OVERLAP,
        "page_size": 2,
        "resume_reread_budget_seconds": 0,
    }
    fields.update(kw)
    result = HandlerWorkLedgerHostMirror(record).handle(
        ModelHostMirrorRequest.model_validate(fields)
    )
    return result.status, result.rows_appended


def _idents(tmp_path: Path) -> list[str]:
    text = (tmp_path / "mirror.md").read_text(encoding="utf-8")
    return [line.rsplit(" | ", 1)[1] for line in text.splitlines()]


def test_a_row_that_arrives_late_with_an_old_stamp_is_appended_exactly_once(
    tmp_path: Path,
) -> None:
    record = Record()
    record.add("first", stamp=NOON, arrived=NOON)
    _tick(tmp_path, record, NOON + timedelta(seconds=30))
    # It arrives after that tick, stamped four overlaps before the newest mirrored stamp.
    record.add(
        "late",
        stamp=NOON - timedelta(seconds=4 * OVERLAP),
        arrived=NOON + timedelta(seconds=90),
    )
    for seconds in (150, 270, 390):
        _tick(tmp_path, record, NOON + timedelta(seconds=seconds))
    assert _idents(tmp_path) == ["first", "late"]


def test_a_late_row_stays_single_while_later_ticks_read_it_again(
    tmp_path: Path,
) -> None:
    record = Record()
    record.add("first", stamp=NOON, arrived=NOON)
    _tick(tmp_path, record, NOON + timedelta(seconds=30))
    record.add(
        "late",
        stamp=NOON - timedelta(hours=5),
        arrived=NOON + timedelta(seconds=40),
    )
    appended = [
        _tick(tmp_path, record, NOON + timedelta(seconds=30 + 120 * n))[1]
        for n in range(1, 30)
    ]
    assert sum(appended) == 1
    assert _idents(tmp_path) == ["first", "late"]


def test_a_pass_longer_than_the_page_bound_resumes_and_finishes(
    tmp_path: Path,
) -> None:
    record = Record()
    record.add("first", stamp=NOON, arrived=NOON)
    _tick(tmp_path, record, NOON + timedelta(seconds=30))
    for n in range(1, 8):
        record.add(
            f"late-{n}",
            stamp=NOON - timedelta(hours=3) + timedelta(seconds=n),
            arrived=NOON + timedelta(seconds=60),
        )
    statuses = [
        _tick(tmp_path, record, NOON + timedelta(seconds=30 + 120 * n), max_pages=1)[0]
        for n in range(1, 10)
    ]
    assert EnumHostMirrorStatus.MIRRORED in statuses
    assert sorted(_idents(tmp_path)) == sorted(
        ["first", *(f"late-{n}" for n in range(1, 8))]
    )


def test_a_state_from_before_the_fix_reads_the_window_again_and_appends_what_is_missing(
    tmp_path: Path,
) -> None:
    record = Record()
    held = _row("first", NOON)
    record.held.append((held, NOON))
    record.add(
        "lost",
        stamp=NOON - timedelta(hours=4),
        arrived=NOON - timedelta(hours=1),
    )
    mirror = tmp_path / "mirror.md"
    mirror.write_text(held.raw_row + "\n", encoding="utf-8")
    (tmp_path / "state.json").write_text(
        json.dumps(
            {
                "watermark": NOON.isoformat(),
                "seen": {"first": NOON.isoformat()},
                "mirror_bytes": mirror.stat().st_size,
            }
        ),
        encoding="utf-8",
    )
    status, appended = _tick(tmp_path, record, NOON + timedelta(seconds=120))
    assert (status, appended) == (EnumHostMirrorStatus.MIRRORED, 1)
    assert _idents(tmp_path) == ["first", "lost"]


def test_a_read_node_without_the_arrival_filter_is_still_mirrored(
    tmp_path: Path,
) -> None:
    record = Record()
    record.knows_arrival = False
    record.add("first", stamp=NOON, arrived=NOON)
    _tick(tmp_path, record, NOON + timedelta(seconds=30))
    record.add(
        "new",
        stamp=NOON + timedelta(seconds=60),
        arrived=NOON + timedelta(seconds=60),
    )
    for n in (1, 2):
        _tick(tmp_path, record, NOON + timedelta(seconds=30 + 120 * n))
    assert _idents(tmp_path) == ["first", "new"]
    # Once the read node knows the filter, a row that arrived during the gap is taken.
    record.add(
        "late",
        stamp=NOON - timedelta(hours=2),
        arrived=NOON + timedelta(seconds=300),
    )
    record.knows_arrival = True
    for n in (3, 4):
        _tick(tmp_path, record, NOON + timedelta(seconds=30 + 120 * n))
    assert _idents(tmp_path) == ["first", "new", "late"]
