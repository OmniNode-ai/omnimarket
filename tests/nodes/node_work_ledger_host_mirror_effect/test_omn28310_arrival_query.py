# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The read node answers a paged rows read by what arrived, and the mirror's adapter asks for it (OMN-28310)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_host_mirror_effect.handlers.adapter_bus_read import (
    BusLedgerRowsReader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)

pytestmark = pytest.mark.unit

NOON = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)


def _payload(ident: str, stamp: datetime) -> dict[str, object]:
    return {
        "row_id": ident,
        "raw_row": f"{stamp:%Y-%m-%dT%H:%M:%SZ} | CLAIM | lane=t | {ident}",
    }


def _request(**fields: object) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {"correlation_id": uuid4(), "query": "rows", **fields}
    )


def test_a_paged_read_by_arrival_returns_a_late_row_and_not_the_ones_held() -> None:
    clock = [NOON]
    reader = InMemoryWorkLedgerQueryReader(now=lambda: clock[0])
    handler = HandlerWorkLedgerQuery(reader=reader)
    reader.ingest(_payload("first", NOON))
    since = NOON - timedelta(days=1)
    clock[0] = NOON + timedelta(minutes=1)
    # A whole-window page first, so a held window exists that the arrival read must not be cut from.
    whole = handler.handle(_request(since=since, page_size=10))
    assert [r.row_id for r in whole.rows] == ["first"]
    clock[0] = NOON + timedelta(minutes=5)
    reader.ingest(_payload("late", NOON - timedelta(hours=3)))

    answer = handler.handle(
        _request(
            since=since,
            until=clock[0],
            page_size=10,
            arrived_since=NOON + timedelta(minutes=1),
        )
    )

    assert answer.status == "ok", answer.error
    assert [r.row_id for r in answer.rows] == ["late"]
    assert answer.matched == 1


def test_arrived_since_is_refused_outside_a_paged_rows_read() -> None:
    with pytest.raises(ValidationError, match="paged rows"):
        _request(arrived_since=NOON)


def test_a_request_that_does_not_use_it_dumps_without_it() -> None:
    dumped = _request(page_size=5).model_dump(mode="json")
    assert "arrived_since" not in dumped
    assert dumped["query"] == EnumWorkLedgerQueryKind.ROWS.value


def test_the_mirror_adapter_sends_a_request_the_read_node_accepts(
    tmp_path: Path,
) -> None:
    sent = tmp_path / "request.json"
    script = tmp_path / "read.py"
    answer = json.dumps(
        {"status": "ok", "rows": [], "next_cursor": None, "freshness": {}}
    )
    script.write_text(
        "import sys, pathlib\n"
        f"pathlib.Path({str(sent)!r}).write_text(sys.stdin.read())\n"
        f"sys.stdout.write({answer!r})\n"
    )

    BusLedgerRowsReader([sys.executable, str(script)], 20, ("CLAIM",)).read_rows(
        since=NOON - timedelta(days=1),
        cursor=None,
        page_size=5,
        arrived_since=NOON,
    )

    request = ModelWorkLedgerQueryRequest.model_validate_json(sent.read_text())
    assert request.arrived_since == NOON
