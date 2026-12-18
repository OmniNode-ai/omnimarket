# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An inbox read prints its open entries as ledger rows with --as-rows (OMN-17427).

The ledger-msg inbox reader (inbox.sh) folds MSG, ACK, HOLD and RELEASE rows of a 24 hour window. With --as-rows the
reader asks the store's windowed inbox point verb instead and prints each open entry as a row the same fold reads:
its stamp, type, sender, id, the lane it is addressed to (or ``all`` for an FYI entry), the receipt cell when the row
has one, and the free text. A query node whose inbox lines carry no stamp cell predates them: the reader reads the
rows of the window instead, so a new reader on an old node answers as the rows read did.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.model_point_query import ModelPointQuery
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.inbox_rows import (
    inbox_lines_as_rows,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import ModelPointAnswer
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
)

pytestmark = pytest.mark.unit

EXAMPLE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_reader_effect/overlay.example.yaml"
)
WATERMARK = datetime(2026, 11, 19, 12, tzinfo=UTC)
POINT = (
    "inbox lane-x: 3 open, 2 need action (HOLD:1 ask:1), 1 FYI, newest=2026-11-19T11:00:00Z",
    "  HOLD id=h-1 from=orch at=2026-11-19T09:00:00Z db:r1: pause the surface",
    "  MSG id=m-2 from=lane-result-sweep at=2026-11-19T10:00:00Z receipt=lane-y@2026-11-19T09:59:00Z "
    "db:r2: the lane ended partial",
    "  FYI MSG id=m-3 from=orch at=2026-11-19T11:00:00Z db:r3: a ruling every lane reads",
)
OLD_POINT = (
    "inbox lane-x: 1 open, 1 need action (HOLD:0 ask:1), 0 FYI, newest=2026-11-19T10:00:00Z",
    "  MSG id=m-2 from=orch db:r2: a node without the stamp cell",
)
ROW = "2026-11-19T10:00:00Z | MSG | from=orch | to=lane-x | id=m-2 | read by the rows verb"


class ByQueryRead:
    """Answers an inbox point read with ``inbox`` and a rows read with ``rows``; records each request."""

    def __init__(self, inbox: tuple[str, ...]) -> None:
        self._answers = {"inbox": inbox, "rows": (ROW,)}
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        return ModelPointAnswer(
            lines=self._answers[query.query], matched=1, watermark=WATERMARK
        )


def run(
    tmp_path: Path, read: ByQueryRead, *extra: str
) -> tuple[int, list[ModelPointQuery]]:
    moved = tmp_path / "overlay.yaml"
    moved.write_text(
        EXAMPLE.read_text(encoding="utf-8").replace(
            "moved_readers: [inbox]", "moved_readers: [ledger-msg-inbox]"
        ),
        encoding="utf-8",
    )
    code = main(
        [
            "--reader",
            "ledger-msg-inbox",
            "--query",
            "inbox",
            "--lane",
            "lane-x",
            "--window-hours",
            "24",
            *extra,
        ],
        environ={"ONEX_LEDGER_READER_OVERLAY": str(moved)},
        point_read=read,  # type: ignore[arg-type]
    )
    return code, read.requests


def test_golden_chain_point_lines_print_as_rows_the_inbox_fold_reads() -> None:
    assert inbox_lines_as_rows(POINT, "lane-x") == (
        "2026-11-19T09:00:00Z | HOLD | from=orch | to=lane-x | id=h-1 | pause the surface",
        "2026-11-19T10:00:00Z | MSG | from=lane-result-sweep | to=lane-x | id=m-2 "
        "| receipt=lane-y@2026-11-19T09:59:00Z | the lane ended partial",
        "2026-11-19T11:00:00Z | MSG | from=orch | to=all | id=m-3 | a ruling every lane reads",
    )


def test_golden_chain_as_rows_prints_rows_from_one_point_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, requests = run(tmp_path, ByQueryRead(POINT), "--as-rows")
    out = capsys.readouterr().out.splitlines()
    assert code in (0, 1)
    assert [r.query for r in requests] == ["inbox"]
    assert out[0].startswith("2026-11-19T09:00:00Z | HOLD | from=orch | to=lane-x")
    assert len(out) == 3


def test_error_chain_lines_without_the_stamp_cell_read_the_rows_of_the_window(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert inbox_lines_as_rows(OLD_POINT, "lane-x") is None
    code, requests = run(tmp_path, ByQueryRead(OLD_POINT), "--as-rows")
    captured = capsys.readouterr()
    assert code in (0, 1)
    assert [r.query for r in requests] == ["inbox", "rows"]
    assert requests[1].kinds == ("MSG", "ACK", "HOLD", "RELEASE")
    assert captured.out.splitlines() == [ROW]
    assert "no stamp cell" in captured.err


def test_error_chain_as_rows_is_refused_off_an_inbox_read() -> None:
    with pytest.raises(SystemExit):
        main(
            ["--reader", "x", "--query", "holds", "--as-rows"],
            environ={"ONEX_LEDGER_READER_OVERLAY": str(EXAMPLE)},
        )


def test_control_without_as_rows_the_point_lines_print_as_they_are(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(tmp_path, ByQueryRead(POINT))
    assert capsys.readouterr().out.splitlines() == list(POINT)
