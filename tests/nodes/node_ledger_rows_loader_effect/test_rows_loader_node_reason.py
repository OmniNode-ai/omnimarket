# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An unreadable ROWS-LOADER line carries the ledger reader node's own reason (OMN-27785).

The loader's own reason (``node-failed-and-no-file-source``) says only that nothing answered, so a
stale watermark, a timeout, a bus error and a reader that is not moved all printed the same line.
"""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.ledger_rows_via_node import (
    LedgerRowsUnreadableError,
    read_ledger_rows_via_node,
)
from omnimarket.models.model_work_ledger_reader import ModelPointAnswer
from omnimarket.nodes.node_ledger_rows_loader_effect.runtime_rows_loader import main
from omnimarket.nodes.node_work_ledger_reader_effect.protocols import (
    ModelPointQuery,
    ProtocolLedgerPointRead,
)
from tests.unit.nodes.node_ledger_rows_loader_effect.test_runtime_rows_loader import (
    env,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    SEAM_NOW,
)

pytestmark = pytest.mark.unit


class FixedPointRead:
    """Every read gives the same answer."""

    def __init__(self, answer: ModelPointAnswer) -> None:
        self._answer = answer

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        return self._answer


def unreadable_line(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    point_read: ProtocolLedgerPointRead,
    *,
    reader: str = "drain-map",
    window: tuple[str, str] = ("--window-hours", "27"),
) -> str:
    code = main(
        ["--reader", reader, *window],
        environ=env(tmp_path),
        point_read=point_read,
        clock=lambda: SEAM_NOW,
    )
    captured = capsys.readouterr()
    assert (code, captured.out) == (69, "")
    return captured.err.strip()


@pytest.mark.parametrize(
    ("answer", "reader", "node_status", "node_reason"),
    [
        (
            ModelPointAnswer(watermark=SEAM_NOW - timedelta(hours=1)),
            "drain-map",
            "stale",
            "watermark-older-than-bound",
        ),
        (
            ModelPointAnswer(error="bus session closed"),
            "drain-map",
            "unreadable",
            "node-read-failed-bus-session-closed",
        ),
        (
            ModelPointAnswer(error="TimeoutError: no answer"),
            "drain-map",
            "unreadable",
            "node-read-failed-timeout-timeouterror-no-answer",
        ),
        (
            ModelPointAnswer(),
            "not-a-moved-reader",
            "not-moved",
            "reader-not-in-moved-readers",
        ),
    ],
)
def test_an_unreadable_line_carries_the_node_reason(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    answer: ModelPointAnswer,
    reader: str,
    node_status: str,
    node_reason: str,
) -> None:
    line = unreadable_line(tmp_path, capsys, FixedPointRead(answer), reader=reader)
    assert "reason=node-failed-and-no-file-source " in line
    assert line.endswith(f"node_status={node_status} node_reason={node_reason}")


def test_an_unreadable_range_line_carries_the_node_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line = unreadable_line(
        tmp_path,
        capsys,
        FixedPointRead(ModelPointAnswer(error="bus session closed")),
        window=("--since", (SEAM_NOW - timedelta(hours=2)).isoformat()),
    )
    assert line.endswith("node_reason=node-read-failed-bus-session-closed")


def test_the_callers_error_carries_the_node_reason_with_its_line_uncut() -> None:
    line = (
        "ROWS-LOADER reader=lane-pr-open status=unreadable source=none "
        "reason=node-failed-and-no-file-source rows=0 fallback_count=0 "
        "node_status=unreadable node_reason=node-read-failed-bus-session-failed-"
        "delegatelaneselectionerror-cannot-locate-the-lane-declaration"
    )

    def runner(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 69, stdout="", stderr=f"{line}\n")

    with pytest.raises(LedgerRowsUnreadableError) as raised:
        read_ledger_rows_via_node("lane-pr-open", 168, runner=runner)
    assert str(raised.value).endswith(line)
