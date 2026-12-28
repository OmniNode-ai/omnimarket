# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader command line takes --since and --until, so a read older than the window cap is not refused (OMN-26850)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    ModelPointAnswer,
    ModelPointQuery,
)
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_filters_ledger_cut5 import (
    EXAMPLE,
    WATERMARK,
    PagedPointRead,
)

pytestmark = pytest.mark.unit


def _env(tmp_path: Path) -> dict[str, str]:
    moved = tmp_path / "overlay.yaml"
    moved.write_text(
        EXAMPLE.read_text(encoding="utf-8").replace(
            "moved_readers: [inbox]", "moved_readers: [rows]"
        ),
        encoding="utf-8",
    )
    return {"ONEX_LEDGER_READER_OVERLAY": str(moved)}


class _TailProbedRead(PagedPointRead):
    """Pages for the read; one fresh answer for the live-tail probe (OMN-23280). A range over the
    node's maximum is several reads (OMN-26609), and each gets the same page."""

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        if query.limit == 1:
            self.requests.append(query)
            return ModelPointAnswer(lines=("tail",), matched=1, watermark=WATERMARK)
        self.requests.append(query)
        return ModelPointAnswer(lines=("row",), matched=1, watermark=WATERMARK)


def _read() -> PagedPointRead:
    return _TailProbedRead([])


BASE = ["--reader", "rows", "--query", "rows"]


def test_since_2000_hours_back_is_not_refused_by_the_window_cap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    since = datetime.now(UTC) - timedelta(hours=2000)
    until = since + timedelta(hours=1)
    read = _read()
    code = main(
        [*BASE, "--since", since.isoformat(), "--until", until.isoformat()],
        environ=_env(tmp_path),
        point_read=read,
    )
    assert code in (0, 1), capsys.readouterr().err
    query = read.requests[0]
    assert query.since == since
    assert query.until == until


def test_since_with_z_suffix_reads_as_utc(tmp_path: Path) -> None:
    read = _read()
    code = main(
        [*BASE, "--since", "2026-06-01T00:00:00Z"],
        environ=_env(tmp_path),
        point_read=read,
    )
    assert code in (0, 1)
    assert read.requests[0].since == datetime(2026, 6, 1, tzinfo=UTC)


def test_window_hours_above_the_cap_is_still_refused(tmp_path: Path) -> None:
    read = _read()
    with pytest.raises(ValueError, match="less than or equal to 720"):
        main(
            [*BASE, "--window-hours", "2000"],
            environ=_env(tmp_path),
            point_read=read,
        )
    assert read.requests == []


def test_since_with_no_zone_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(
            [*BASE, "--since", "2026-06-01T00:00:00"],
            environ=_env(tmp_path),
            point_read=_read(),
        )


def test_until_without_since_is_refused(tmp_path: Path) -> None:
    with pytest.raises(
        ValueError, match=r"since and until are only|until needs since|exactly one"
    ):
        main(
            [*BASE, "--window-hours", "24", "--until", "2026-06-01T00:00:00Z"],
            environ=_env(tmp_path),
            point_read=_read(),
        )


def test_rows_read_adapter_refuses_window_above_cap_but_not_a_since_2000h_back(
    tmp_path: Path,
) -> None:
    from omnimarket.nodes.node_work_ledger_reader_effect.adapters.rows_read import (
        MAX_WINDOW_HOURS,
        LedgerRowsUnreadableError,
        read_history_rows,
        read_window_rows,
    )

    env = _env(tmp_path)
    with pytest.raises(LedgerRowsUnreadableError, match="a rows window is 1 to"):
        read_window_rows("rows", MAX_WINDOW_HOURS + 1, environ=env, point_read=_read())
    read = _read()
    since = WATERMARK - timedelta(hours=2000)
    lines = read_history_rows(
        "rows",
        since,
        environ=env,
        point_read=read,
        clock=lambda: WATERMARK + timedelta(seconds=10),
    )
    assert lines == ("row",)
    assert read.requests[0].since == since
