# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read window longer than the declared maximum is refused before any row is read (OMN-26609).

The maximum is the settings store's ``max_rows_window_days`` for the node, else the contract's
``work_ledger_query.rows_max_window_days``. A read with no start is a read of the whole record.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerWindowBoundRefusal,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ProtocolWorkLedgerQueryReader,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    NOW,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)


class _SpyLedger:
    """An empty store that records every read asked of it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def freshness(self, **_: object) -> tuple[None, None]:
        self.calls.append("freshness")
        return None, None

    def read_rows(self, **_: object) -> tuple[()]:
        self.calls.append("read_rows")
        return ()

    def read_parity_receipts(self, **_: object) -> tuple[()]:
        self.calls.append("read_parity_receipts")
        return ()


def _ask(ledger: _SpyLedger, **fields: object) -> ModelWorkLedgerQueryResult:
    reader = cast(ProtocolWorkLedgerQueryReader, ledger)
    handler = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    request = ModelWorkLedgerQueryRequest.model_validate(
        {"correlation_id": CORRELATION, "query": EnumWorkLedgerQueryKind.ROWS, **fields}
    )
    return handler.handle(request)


def _declared_days() -> int:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return int(contract["work_ledger_query"]["rows_max_window_days"])


def _assert_refused(
    result: ModelWorkLedgerQueryResult, ledger: _SpyLedger, days: int
) -> None:
    assert result.status == "refused"
    assert result.refusal is not None
    assert result.refusal.code == "window_over_bound"
    assert isinstance(result.refusal, ModelWorkLedgerWindowBoundRefusal)
    assert result.refusal.max_window_days == days
    assert f"{days} days" in result.refusal.suggestion
    assert result.rows == ()
    assert result.lines == ()
    assert result.freshness is None
    assert ledger.calls == []


@pytest.mark.parametrize(
    "query",
    [
        EnumWorkLedgerQueryKind.ROWS,
        EnumWorkLedgerQueryKind.RULINGS,
        EnumWorkLedgerQueryKind.NEWEST_PER_LANE,
    ],
)
def test_a_window_one_second_over_the_maximum_is_refused_before_any_read(
    query: EnumWorkLedgerQueryKind,
) -> None:
    days = _declared_days()
    ledger = _SpyLedger()

    result = _ask(ledger, query=query, since=NOW - timedelta(days=days, seconds=1))

    _assert_refused(result, ledger, days)


def test_a_paged_read_of_a_longer_window_is_refused() -> None:
    days = _declared_days()
    ledger = _SpyLedger()

    result = _ask(
        ledger, since=NOW - timedelta(hours=1000), page_size=100, lines_only=True
    )

    _assert_refused(result, ledger, days)


@pytest.mark.parametrize(
    "fields",
    [
        {"full": True, "page_size": 100},
        {"query": EnumWorkLedgerQueryKind.RULINGS},
        {"query": EnumWorkLedgerQueryKind.NEWEST_PER_LANE},
        {"row_ref": "2026-09-01T00:00:00Z"},
    ],
    ids=["full-paged", "rulings", "newest-per-lane", "row-ref"],
)
def test_a_read_with_no_start_is_the_whole_record_and_is_refused(
    fields: dict[str, object],
) -> None:
    ledger = _SpyLedger()

    result = _ask(ledger, **fields)

    _assert_refused(result, ledger, _declared_days())


def test_a_window_of_exactly_the_maximum_is_read() -> None:
    ledger = _SpyLedger()

    result = _ask(ledger, since=NOW - timedelta(days=_declared_days()))

    assert result.status != "refused", result.refusal
    assert "read_rows" in ledger.calls


def test_the_longest_reader_window_hours_read_is_still_answered() -> None:
    """The reader caps window_hours at 720; its since is read a little later than it was computed."""
    ledger = _SpyLedger()

    result = _ask(ledger, since=NOW - timedelta(hours=720, minutes=10))

    assert result.status != "refused", result.refusal


def test_a_long_past_window_that_is_short_is_read() -> None:
    ledger = _SpyLedger()

    result = _ask(
        ledger,
        since=NOW - timedelta(days=200),
        until=NOW - timedelta(days=199),
    )

    assert result.status != "refused", result.refusal


def test_a_rows_read_with_no_start_keeps_the_default_window() -> None:
    ledger = _SpyLedger()

    result = _ask(ledger)

    assert result.status != "refused", result.refusal
    assert result.bounded is True


def test_the_settings_document_replaces_the_contract_maximum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "default_rows_window_days: 3\nmax_rows_window_days: 5\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_LEDGER_QUERY_OVERLAY", str(overlay))
    ledger = _SpyLedger()

    result = _ask(ledger, since=NOW - timedelta(days=6))

    _assert_refused(result, ledger, 5)
