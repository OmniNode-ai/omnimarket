# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One rows read has a bound on its cost: the default window, a typed refusal of a whole-table read.

Dev measured 46 whole-table reads of about 798,000 rows in 30 minutes; each stalled the runtime's
event loop and starved the deploy's ledger proof. A rows read that names no ``full`` never reads or
copies more than the declared default window, a ``full`` read of the whole table is refused with a
typed error naming the bound unless the contract allows it, and a read over the declared row count
logs its request shape once.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ProtocolWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)
UNTIL = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
DAYS_HELD = 10
PER_DAY = 100


def _section() -> dict[str, object]:
    with CONTRACT.open(encoding="utf-8") as handle:
        return cast(dict[str, object], yaml.safe_load(handle)["work_ledger_query"])


class Store:
    """A ten day ledger; counts the rows the store hands the node."""

    def __init__(self) -> None:
        start = UNTIL - timedelta(days=DAYS_HELD)
        records: list[ModelWorkLedgerRowRecord] = []
        for i in range(DAYS_HELD * PER_DAY):
            stamp = start + timedelta(days=1) * (i / PER_DAY)
            text = f"{stamp.strftime('%Y-%m-%dT%H:%M:%SZ')} | STATUS | lane=l{i % 3} | n={i}"
            records.append(
                ModelWorkLedgerRowRecord(
                    row_id=f"r{i:06d}",
                    row_ts=stamp,
                    row_type="STATUS",
                    row_lane=f"l{i % 3}",
                    text=text,
                    raw_row=text,
                    source="onex-ledger",
                    projected_at=stamp,
                )
            )
        self.records = tuple(records)
        self.rows_handed_back = 0

    def read_rows(
        self, *, since: datetime | None, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        rows = tuple(
            r
            for r in self.records
            if (since is None or r.row_ts >= since) and r.row_ts <= until
        )
        self.rows_handed_back += len(rows)
        return rows

    def read_parity_receipts(
        self, *, since: datetime, until: datetime
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        return ()

    def freshness(self, *, until: datetime) -> tuple[datetime | None, datetime | None]:
        return self.records[-1].row_ts, self.records[-1].row_ts


def _handler(store: Store, contract: Path = CONTRACT) -> HandlerWorkLedgerQuery:
    return HandlerWorkLedgerQuery(
        contract_path=contract,
        reader=cast(ProtocolWorkLedgerQueryReader, store),
        now=lambda: UNTIL,
    )


def _ask(
    handler: HandlerWorkLedgerQuery, **kwargs: object
) -> ModelWorkLedgerQueryResult:
    return handler.handle(
        ModelWorkLedgerQueryRequest(
            correlation_id=uuid4(), query="rows", now=UNTIL, until=UNTIL, **kwargs
        )
    )


@pytest.fixture(autouse=True)
def _no_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ONEX_LEDGER_QUERY_OVERLAY", raising=False)


def test_rows_read_with_no_since_and_no_full_reads_only_the_default_window() -> None:
    days = cast(int, _section()["rows_default_window_days"])
    store = Store()
    answer = _ask(_handler(store))
    assert answer.error is None
    assert store.rows_handed_back <= days * PER_DAY + 1
    assert answer.bounded is True


def test_full_read_of_the_whole_table_is_refused_with_a_typed_error_naming_the_bound() -> (
    None
):
    store = Store()
    answer = _ask(_handler(store), full=True)
    assert answer.status == "refused"
    assert answer.refusal is not None
    assert answer.refusal.code == "full_read_refused"
    assert answer.refusal.window_days == _section()["rows_default_window_days"]
    assert str(_section()["rows_default_window_days"]) in answer.refusal.suggestion
    assert answer.rows == ()
    assert store.rows_handed_back == 0


def test_full_read_runs_when_the_contract_allows_it(tmp_path: Path) -> None:
    with CONTRACT.open(encoding="utf-8") as handle:
        contract = yaml.safe_load(handle)
    contract["work_ledger_query"]["rows_full_read_allowed"] = True
    allowed = tmp_path / "contract.yaml"
    allowed.write_text(yaml.safe_dump(contract), encoding="utf-8")
    store = Store()
    whole = _ask(_handler(store, allowed), full=True)
    # the flag does not widen a read past the declared window maximum (OMN-26609)
    assert whole.refusal is not None
    assert whole.refusal.code == "window_over_bound"
    assert store.rows_handed_back == 0
    answer = _ask(
        _handler(store, allowed), full=True, since=UNTIL - timedelta(days=DAYS_HELD)
    )
    assert answer.status == "ok"
    assert store.rows_handed_back == DAYS_HELD * PER_DAY


def test_a_held_read_cut_does_not_copy_the_parsed_window() -> None:
    from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
        work_ledger_query_replay as replay,
    )
    from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_read_cache import (
        HeldRead,
    )

    store = Store()
    parsed = replay.parse_rows(store.records)
    held = HeldRead.build(
        since=None,
        until=UNTIL,
        parsed=parsed,
        record_ts=[r.row_ts for r in store.records],
        newest_row_ts=store.records[-1].row_ts,
        newest_projected_at=store.records[-1].row_ts,
        records=store.records,
    )
    assert held is not None
    cut, rows_read = held.cut(None)
    assert rows_read == len(store.records)
    assert len(cut) == len(parsed)
    assert not isinstance(cut, list)
    assert cut[-1] is parsed[-1]
    assert list(cut[-3:]) == parsed[-3:]


def test_a_read_over_the_declared_row_count_logs_its_request_shape(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with CONTRACT.open(encoding="utf-8") as handle:
        contract = yaml.safe_load(handle)
    contract["work_ledger_query"]["rows_shape_log_over_rows"] = 50
    low = tmp_path / "contract.yaml"
    low.write_text(yaml.safe_dump(contract), encoding="utf-8")
    store = Store()
    with caplog.at_level(logging.WARNING):
        _ask(_handler(store, low), lane="l1", limit=5)
    shapes = [
        r.getMessage() for r in caplog.records if "request shape" in r.getMessage()
    ]
    assert len(shapes) == 1
    for part in ("query=rows", "since=", "full=False", "limit=5", "lane=l1"):
        assert part in shapes[0]
