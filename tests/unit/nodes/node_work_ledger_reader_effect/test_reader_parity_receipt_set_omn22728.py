# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A receipt set that lacks a closed day's row reads parity broken (OMN-22728, AC2).

The parity answer is the query node's own ``window_parity`` over real receipt rows. Receipts are
written for the previous UTC day, so today without a receipt stays unmeasured, not broken.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_replay import (
    parse_rows,
    window_parity,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import (
    InMemoryEventSink,
    answer_from_json,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderParity,
    ModelPointAnswer,
    ModelPointQuery,
)
from tests.test_golden_chain_work_ledger_query import fixture_records
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_chain_events import (
    inbox,
    overlay,
)

pytestmark = pytest.mark.unit

CLOCK = datetime(2026, 10, 2, 12, tzinfo=UTC)
# The reader's 48 hour parity window at CLOCK touches two closed days and today.
DAYS = ("2026-09-30", "2026-10-01", "2026-10-02")


def _answer(receipt_days: tuple[str, ...]) -> ModelPointAnswer:
    (receipt,) = [r for r in fixture_records() if r.row_lane == "work-ledger-parity"]
    records = []
    for day in receipt_days:
        raw = receipt.raw_row.replace("day=2026-09-30", f"day={day}")
        records.append(
            receipt.model_copy(
                update={
                    "raw_row": raw,
                    "text": raw,
                    "row_id": work_ledger_row_id(raw),
                }
            )
        )
    parity = window_parity(DAYS, parse_rows(records))
    payload = {
        "correlation_id": "c",
        "status": "ok",
        "watermark": CLOCK.isoformat(),
        "lines": [],
        "parity": json.loads(parity.model_dump_json()),
    }
    return answer_from_json(payload, "c")


class _Read:
    def __init__(self, parity: ModelPointAnswer) -> None:
        self._parity = parity

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        if query.query == "rows":
            return self._parity
        return ModelPointAnswer(lines=("x",), watermark=CLOCK)


@pytest.mark.parametrize(
    ("receipt_days", "expected"),
    [
        pytest.param(
            ("2026-09-30",), EnumReaderParity.NOT_EXACT, id="closed-day-row-missing"
        ),
        pytest.param(
            ("2026-09-30", "2026-10-01"),
            EnumReaderParity.UNMEASURED,
            id="only-today-missing",
        ),
        pytest.param(DAYS, EnumReaderParity.EXACT, id="complete"),
    ],
)
def test_parity_over_a_receipt_set(
    receipt_days: tuple[str, ...], expected: EnumReaderParity
) -> None:
    result = HandlerWorkLedgerReader(
        overlay(),
        _Read(_answer(receipt_days)),
        InMemoryEventSink(),
        clock=lambda: CLOCK,
    ).handle(inbox(read_parity=True))
    assert result.parity is expected
