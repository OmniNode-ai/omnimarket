# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader command line reads rows from a UTC instant at any age (OMN-20148).

``--window-hours`` is capped at 720, so a row older than 30 days (a ruling stamped 1579 hours back)
was unreachable from the command line, though the request model and the history read take ``since``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.models import ModelPointAnswer
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_filters_ledger_cut5 import (
    EXAMPLE,
    WATERMARK,
    PagedPointRead,
)

pytestmark = pytest.mark.unit


def _moved(tmp_path: Path) -> dict[str, str]:
    moved = tmp_path / "overlay.yaml"
    moved.write_text(
        EXAMPLE.read_text(encoding="utf-8").replace(
            "moved_readers: [inbox]", "moved_readers: [rows]"
        ),
        encoding="utf-8",
    )
    return {"ONEX_LEDGER_READER_OVERLAY": str(moved)}


def test_since_reaches_a_row_past_the_window_cap(tmp_path: Path) -> None:
    read = PagedPointRead(
        [ModelPointAnswer(lines=("old-row",), matched=1, watermark=WATERMARK)]
    )
    code = main(
        [
            "--reader", "rows", "--query", "rows",
            "--since", "2026-09-30T15:01:08Z",
            "--kind", "RULING",
        ],
        environ=_moved(tmp_path),
        point_read=read,
    )  # fmt: skip
    assert code in (0, 1)
    [query] = read.requests
    assert query.since == datetime(2026, 9, 30, 15, 1, 8, tzinfo=UTC)
    assert query.kinds == ("RULING",)


def test_since_and_window_hours_together_are_refused(tmp_path: Path) -> None:
    read = PagedPointRead([])
    with pytest.raises(ValueError, match="exactly one of window_hours or since"):
        main(
            [
                "--reader", "rows", "--query", "rows",
                "--since", "2026-09-30T15:01:08Z", "--window-hours", "24",
            ],
            environ=_moved(tmp_path),
            point_read=read,
        )  # fmt: skip


def test_since_that_is_not_a_utc_instant_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(
            ["--reader", "rows", "--query", "rows", "--since", "yesterday"],
            environ=_moved(tmp_path),
            point_read=PagedPointRead([]),
        )
