# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23153: the hourly writer appends the day's table-to-topic receipt once the window has closed."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from omnimarket.nodes.node_friction_rollup_tick_effect.protocols.protocol_ledger_appender import (
    InMemoryLedgerAppender,
)
from omnimarket.nodes.node_work_ledger_parity_receipt_effect.handlers.handler_parity_receipt import (
    HandlerParityReceipt,
)
from omnimarket.nodes.node_work_ledger_parity_receipt_effect.protocols.protocol_parity_check import (
    InMemoryParityCheck,
)
from tests.nodes.node_work_ledger_parity_receipt_effect.support import (
    CLEAN,
    DAILY_PREFIX,
    DAY,
    FakeDayRows,
    dsn_source,
    request_for,
    write_world,
)

pytestmark = pytest.mark.unit

CELL = "query:0,holds:0,inbox:0,catchup:0,open-rulings:0,open-claims:0"
PARITY = CLEAN.replace("| exact=yes |", f"| exact=yes | verb_diff={CELL} |")
WRITTEN = f"{DAILY_PREFIX}actor=script:x | model=none | day={DAY} | state=RED | x"


def _handler() -> tuple[HandlerParityReceipt, InMemoryLedgerAppender]:
    appender = InMemoryLedgerAppender()
    handler = HandlerParityReceipt(
        runner=InMemoryParityCheck(), appender=appender, dsn_source=dsn_source()
    )
    return handler, appender


def test_daily_receipt_verb_comparison_tick_appends_after_the_close_with_the_days_verbs(
    tmp_path: Path,
) -> None:
    ledger, fields = write_world(tmp_path, [PARITY])
    handler, appender = _handler()
    result = handler.write_daily_receipt(
        request_for(tmp_path, ledger, fields), FakeDayRows
    )
    assert (result.state, result.day, result.exit_code) == ("APPENDED", DAY, 0)
    [(_, row)] = appender.rows
    assert row.startswith(DAILY_PREFIX)
    assert f"| day={DAY} | state=GREEN |" in row
    assert f"| verb_diff={CELL} |" in row


@pytest.mark.parametrize(
    ("now", "rows", "state"),
    [
        ("2026-10-05T00:09:59Z", [PARITY], "NOT-YET"),
        ("2026-10-05T00:40:00Z", [], "NOT-YET"),
        ("2026-10-05T01:40:00Z", [PARITY, WRITTEN], "PRESENT"),
    ],
    ids=["before-the-close", "no-verb-comparison-yet", "already-written"],
)
def test_daily_receipt_verb_comparison_tick_writes_nothing_when_nothing_is_owed(
    tmp_path: Path, now: str, rows: list[str], state: str
) -> None:
    ledger, fields = write_world(tmp_path, rows)
    handler, appender = _handler()
    result = handler.write_daily_receipt(
        request_for(tmp_path, ledger, fields, now=now), FakeDayRows
    )
    assert (result.state, result.exit_code) == (state, 0)
    assert appender.rows == []


def test_daily_receipt_exact_tick_fails_when_a_side_cannot_be_read(
    tmp_path: Path,
) -> None:
    ledger, fields = write_world(tmp_path, [PARITY])
    handler, appender = _handler()
    result = handler.write_daily_receipt(
        request_for(tmp_path, ledger, fields),
        partial(FakeDayRows, fail="no partitions"),
    )
    assert (result.state, result.exit_code) == ("FAILED", 1)
    assert "no partitions" in result.error_message
    assert appender.rows == []
