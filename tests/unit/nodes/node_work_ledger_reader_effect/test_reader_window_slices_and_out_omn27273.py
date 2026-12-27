# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27273: the reader halves a refused time window and writes --out without stdout bound.

The reader's command read halves a refused window by time, follows next_cursor from the same
row, and merges the slices in order without a repeat. With --out the rows go to a file and
stdout prints only a summary line, bypassing the detail capture bound.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect import (
    runtime_work_ledger_reader as entrypoint,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderRequest,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models.model_detail_capture import (
    ModelDetailCaptureSettings,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_filters_ledger_cut5 import (
    EXAMPLE,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    SEAM_NOW,
    reader,
)

pytestmark = pytest.mark.unit

T0 = datetime(2026, 11, 9, 0, 0, 0, tzinfo=UTC)
REFUSAL = (
    "node-error:node refused the request: the read would take over "
    "50000 rows from the store, so it was not read; ask with a limit"
)


def _rows(n: int) -> tuple[str, ...]:
    return tuple(f"row-{i:04d}" for i in range(n))


def _since_until_request(
    since: datetime, until: datetime, **fields: object
) -> ModelReaderRequest:
    return ModelReaderRequest(
        reader="rows",
        query=EnumReaderQuery.ROWS,
        since=since,
        until=until,
        **fields,
    )


class TimeBoundedNode:
    """Refuses any window holding more than *max_rows* rows; otherwise serves them."""

    def __init__(self, rows: tuple[str, ...], max_rows: int = 4) -> None:
        self._rows = rows
        self._max = max_rows
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        since = query.since or T0
        until = query.until or (T0 + timedelta(hours=100))
        if query.limit == 1:  # the live-tail freshness probe (OMN-23280)
            return ModelPointAnswer(lines=(), matched=0, watermark=SEAM_NOW)
        in_window = [
            (i, r)
            for i, r in enumerate(self._rows)
            if since <= T0 + timedelta(hours=i) <= until
        ]
        if len(in_window) > self._max:
            return ModelPointAnswer(error=REFUSAL)
        lines = tuple(r for _, r in in_window)
        return ModelPointAnswer(
            lines=lines,
            matched=len(self._rows),
            watermark=SEAM_NOW,
        )


class AlwaysRefuses:
    """Always refuses with the row-bound text."""

    def __init__(self) -> None:
        self.calls = 0

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.calls += 1
        return ModelPointAnswer(error=REFUSAL)


class SimpleNode:
    """Serves all rows unconditionally."""

    def __init__(self, rows: tuple[str, ...]) -> None:
        self._rows = rows

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        return ModelPointAnswer(
            lines=self._rows,
            matched=len(self._rows),
            watermark=SEAM_NOW,
        )


def _env(tmp_path: Path) -> dict[str, str]:
    moved = tmp_path / "overlay.yaml"
    moved.write_text(
        EXAMPLE.read_text(encoding="utf-8").replace(
            "moved_readers: [inbox]", "moved_readers: [rows]"
        ),
        encoding="utf-8",
    )
    return {"ONEX_LEDGER_READER_OVERLAY": str(moved)}


class OldRowsProjectedLongAgo(TimeBoundedNode):
    """Each window's watermark is its own newest projection, as the query node reports it."""

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        answer = super().read(query)
        if answer.error is not None or query.limit == 1:
            return answer
        newest = query.until or (T0 + timedelta(hours=8))
        age = (T0 + timedelta(hours=8)) - newest
        return answer.model_copy(update={"watermark": SEAM_NOW - age})


def test_a_halved_read_is_as_fresh_as_its_newest_half_not_its_oldest() -> None:
    """OMN-28005: rows of weeks ago carry projections of weeks ago; that is not a stale store."""
    rows = _rows(8)
    node = OldRowsProjectedLongAgo(rows, max_rows=4)
    result = reader(node, clock=SEAM_NOW, page_size=64, max_pages=50).handle(
        ModelReaderRequest(reader="rows", query=EnumReaderQuery.ROWS, since=T0)
    )
    assert result.status is EnumReaderStatus.OK, result.reason
    assert result.lines == rows


def test_ledger_read_halves_refused_window_node_slices_by_time() -> None:
    rows = _rows(8)
    node = TimeBoundedNode(rows, max_rows=4)
    result = reader(node, clock=SEAM_NOW, page_size=64, max_pages=50).handle(
        _since_until_request(since=T0, until=T0 + timedelta(hours=8))
    )
    assert result.status is EnumReaderStatus.OK, result.reason
    assert result.lines == rows
    assert len(result.lines) == 8
    assert len(set(result.lines)) == 8


def test_ledger_read_smallest_window_refusal_names_the_window() -> None:
    node = AlwaysRefuses()
    result = reader(node, clock=SEAM_NOW, page_size=64, max_pages=50).handle(
        _since_until_request(since=T0, until=T0 + timedelta(hours=3))
    )
    assert result.status is EnumReaderStatus.UNREADABLE
    assert "read-window-over-row-bound" in result.reason
    assert node.calls <= 64


def test_cli_out_writes_rows_to_file_stdout_is_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = _rows(5)
    node = SimpleNode(rows * 1)
    out_path = tmp_path / "rows.txt"
    settings = ModelDetailCaptureSettings(max_bytes=100, head_lines=2, tail_lines=2)
    rc = entrypoint.main(
        [
            "--reader",
            "rows",
            "--query",
            "rows",
            "--window-hours",
            "24",
            "--out",
            str(out_path),
        ],
        environ=_env(tmp_path),
        point_read=node,
        detail_settings=settings,
    )
    assert rc in (0, 1)
    assert out_path.read_text(encoding="utf-8") == "\n".join(rows) + "\n"
    assert capsys.readouterr().out == f"rows=5 path={out_path}\n"


def test_cli_without_out_over_detail_bound_exits_69(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = _rows(20)
    node = SimpleNode(rows)
    settings = ModelDetailCaptureSettings(max_bytes=100, head_lines=2, tail_lines=2)
    rc = entrypoint.main(
        [
            "--reader",
            "rows",
            "--query",
            "rows",
            "--window-hours",
            "24",
        ],
        environ=_env(tmp_path),
        point_read=node,
        detail_settings=settings,
    )
    captured = capsys.readouterr()
    assert rc == 69
    assert captured.out == ""
    assert "reason=answer-over-stdout-bound" in captured.err
    assert "detail capture bounded" not in captured.out
