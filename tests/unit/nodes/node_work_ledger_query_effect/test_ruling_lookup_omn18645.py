# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Direct ruling lookups on the work ledger query node (OMN-18645).

The publish guard's question (the RULING rows since a lane's newest CLAIM, with the lane's own ACK
rows) is answered by lookup: the CLAIM from the latest table by key, the rows by the rows table's
row_ts index. Golden chain: the reader asks ruling-since and prints the CLAIM, RULING and ACK lines.
Error chain: a missing table or index is a typed missing_state refusal and the reader is unreadable
with the cause in its reason; a database fault is an error answer. Neither is an empty page. The
statements select by row type, lane and stamp and never match the row text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerRowRecord,
    ModelWorkLedgerStateRefusal,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ProtocolWorkLedgerQueryReader,
    WorkLedgerReadError,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_ruling_lookup import (
    RulingLookup,
    WorkLedgerMissingStateError,
    postgres_ruling_at,
    postgres_rulings_since,
    required_names,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import (
    InMemoryEventSink,
    answer_from_json,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers.handler_work_ledger_reader import (
    failure_reason,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelPointAnswer,
    ModelPointQuery,
    ModelReaderRequest,
)
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_chain_events import (
    overlay,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 5, 22, 0, tzinfo=UTC)
WATERMARK = datetime(2026, 12, 5, 21, 59, 50, tzinfo=UTC)
CLAIM = "2026-12-05T20:00:00Z | CLAIM | lane=lane-a | ticket=OMN-1 | parent_ticket=OMN-2 | work"
RULING = "2026-12-05T20:30:00Z | RULING | lane=orchestrator | ticket=OMN-1 | question=q | kind=process | answer"
ACK = "2026-12-05T20:40:00Z | ACK | lane=lane-a | from=lane-a | to=orchestrator | re=x | ack"


def record(raw: str) -> ModelWorkLedgerRowRecord:
    stamp, kind = raw.split(" | ")[:2]
    return ModelWorkLedgerRowRecord(
        row_id=f"row-{stamp}",
        row_ts=datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC),
        row_type=kind,
        row_lane="lane-a",
        text=raw,
        raw_row=raw + "\ncontinuation",
        source="test",
    )


class FakeRulingReader:
    """The two lookups over fixed rows; records every call; fails as told."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, dict[str, object]]] = []

    def read_rulings_since(self, *, lane: str, since: datetime | None) -> RulingLookup:
        self.calls.append(("since", {"lane": lane, "since": since}))
        if self.error is not None:
            raise self.error
        return RulingLookup(record(CLAIM), (record(RULING), record(ACK)), WATERMARK)

    def read_ruling_at(self, *, at: datetime, lane: str | None) -> RulingLookup:
        self.calls.append(("at", {"at": at, "lane": lane}))
        if self.error is not None:
            raise self.error
        return RulingLookup(None, (record(RULING),), WATERMARK)


def node(reader: object) -> HandlerWorkLedgerQuery:
    return HandlerWorkLedgerQuery(
        reader=cast("ProtocolWorkLedgerQueryReader", reader), now=lambda: NOW
    )


def ask(**fields: object) -> ModelWorkLedgerQueryRequest:
    return ModelWorkLedgerQueryRequest.model_validate(
        {"correlation_id": str(uuid4()), "query": "open-rulings", **fields}
    )


class NodePointRead:
    """The query node in process, as the reader's read port: the typed request in, JSON out."""

    def __init__(self, handler: HandlerWorkLedgerQuery) -> None:
        self._node = handler
        self.requests: list[ModelPointQuery] = []

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        self.requests.append(query)
        correlation = str(uuid4())
        payload = {"correlation_id": correlation, **query.model_dump(exclude_none=True)}
        for empty in ("lanes", "kinds"):
            if not payload.get(empty):
                payload.pop(empty, None)
        result = self._node.handle(ModelWorkLedgerQueryRequest.model_validate(payload))
        return answer_from_json(result.model_dump(mode="json"), correlation)


def reader_for(
    handler: HandlerWorkLedgerQuery,
) -> tuple[HandlerWorkLedgerReader, NodePointRead]:
    read = NodePointRead(handler)
    return (
        HandlerWorkLedgerReader(
            overlay(moved_readers=("git-admission-ruling-reread",)),
            read,
            InMemoryEventSink(),
            clock=lambda: NOW,
        ),
        read,
    )


def test_golden_rulings_since_answers_the_claim_rulings_and_acks_by_lookup() -> None:
    fake = FakeRulingReader()
    result = node(fake).handle(ask(lane="lane-a"))
    assert result.status == "ok"
    assert result.error is None
    assert result.watermark == WATERMARK
    assert result.page_size == 3
    assert result.lines == (
        "RULINGS-SINCE lane=lane-a claim=2026-12-05T20:00:00Z rulings=1 acks=1",
        CLAIM,
        RULING,
        ACK,
    )
    assert fake.calls == [("since", {"lane": "lane-a", "since": None})]


def test_golden_ruling_on_reads_one_key() -> None:
    fake = FakeRulingReader()
    result = node(fake).handle(ask(row_ref="2026-12-05T20:30:00Z:orchestrator"))
    assert result.status == "ok"
    assert result.lines == (
        "RULING-AT key=2026-12-05T20:30:00Z:orchestrator n=1",
        RULING,
    )
    assert fake.calls == [
        (
            "at",
            {"at": datetime(2026, 12, 5, 20, 30, tzinfo=UTC), "lane": "orchestrator"},
        )
    ]


def test_error_missing_state_is_a_typed_refusal_never_an_empty_page() -> None:
    fake = FakeRulingReader(
        WorkLedgerMissingStateError(("omninode_internal.work_ledger_latest",))
    )
    result = node(fake).handle(ask(lane="lane-a"))
    assert result.status == "refused"
    assert result.refusal is not None
    assert result.refusal.code == "missing_state"
    assert isinstance(result.refusal, ModelWorkLedgerStateRefusal)
    assert result.refusal.missing == ("omninode_internal.work_ledger_latest",)
    assert result.lines == ()


def test_error_a_reader_without_the_lookups_refuses_missing_state() -> None:
    result = node(object()).handle(ask(lane="lane-a"))
    assert result.status == "refused"
    assert result.refusal is not None
    assert result.refusal.code == "missing_state"


def test_error_database_fault_is_an_error_answer() -> None:
    result = node(FakeRulingReader(WorkLedgerReadError("database unavailable"))).handle(
        ask(lane="lane-a")
    )
    assert result.status == "error"
    assert result.error == "database unavailable"
    assert result.lines == ()


def test_open_rulings_names_exactly_one_form() -> None:
    with pytest.raises(ValidationError):
        ask()
    with pytest.raises(ValidationError):
        ask(lane="lane-a", ticket="OMN-1")
    assert ask(ticket="OMN-1").query is EnumWorkLedgerQueryKind.OPEN_RULINGS


class RecordingQuery:
    """The Postgres reader's ``_query`` seam: answers by statement, records what ran."""

    def __init__(self, present: dict[str, bool], claim: tuple[Any, ...] | None) -> None:
        self.present = present
        self.claim = claim
        self.statements: list[tuple[str, tuple[object, ...]]] = []

    def __call__(self, sql: str, params: tuple[object, ...]) -> list[tuple[Any, ...]]:
        self.statements.append((sql, params))
        if "to_regclass" in sql:
            names = cast("list[str]", params[0])
            return [(name, self.present.get(name, True)) for name in names]
        if "l.row_type = 'CLAIM'" in sql:
            return [self.claim] if self.claim else []
        if "max(at)" in sql:
            return [(WATERMARK,)]
        return []


NAMES = required_names(
    "omninode_internal.work_ledger_rows", "omninode_internal.work_ledger_latest"
)
CLAIM_ROW = (
    "row-c",
    datetime(2026, 12, 5, 20, 0, tzinfo=UTC),
    "CLAIM",
    "lane-a",
    CLAIM,
    "s",
    NOW,
)


def test_statements_select_by_type_lane_and_stamp_never_by_row_text() -> None:
    query = RecordingQuery({}, CLAIM_ROW)
    earlier = datetime(2026, 12, 1, tzinfo=UTC)
    found = postgres_rulings_since(query, NAMES, lane="lane-a", since=earlier)
    postgres_ruling_at(query, NAMES, at=earlier, lane=None)
    assert found.claim is not None
    assert found.claim.text == CLAIM
    assert found.watermark == WATERMARK
    [since_read] = [s for s in query.statements if "r.row_ts >= %s" in s[0]]
    assert since_read[1] == (earlier, "lane-a")  # the earlier of since and the claim
    for sql, _ in query.statements:
        where = sql.partition("WHERE")[2]
        assert "raw_row" not in where
        assert "strpos" not in sql
        assert "position(" not in sql


def test_start_is_the_claim_when_no_since_and_nothing_without_either() -> None:
    query = RecordingQuery({}, CLAIM_ROW)
    postgres_rulings_since(query, NAMES, lane="lane-a", since=None)
    [since_read] = [s for s in query.statements if "r.row_ts >= %s" in s[0]]
    assert since_read[1][0] == CLAIM_ROW[1]
    lone = RecordingQuery({}, None)
    found = postgres_rulings_since(lone, NAMES, lane="lane-a", since=None)
    assert found.claim is None
    assert found.rows == ()
    assert not [s for s in lone.statements if "r.row_ts >= %s" in s[0]]


def test_a_missing_index_raises_before_any_row_is_read() -> None:
    query = RecordingQuery(
        {"omninode_internal.idx_work_ledger_rows_ts": False}, CLAIM_ROW
    )
    with pytest.raises(WorkLedgerMissingStateError) as raised:
        postgres_rulings_since(query, NAMES, lane="lane-a", since=None)
    assert raised.value.missing == ("omninode_internal.idx_work_ledger_rows_ts",)
    assert len(query.statements) == 1
    with pytest.raises(WorkLedgerMissingStateError):
        required_names("omninode_internal.work_ledger_rows", None)


def test_golden_chain_the_reader_asks_ruling_since_and_prints_the_lines() -> None:
    reader, read = reader_for(node(FakeRulingReader()))
    since = NOW - timedelta(days=2)
    result = reader.handle(
        ModelReaderRequest(
            reader="git-admission-ruling-reread",
            query=EnumReaderQuery.RULING_SINCE,
            lane="lane-a",
            since=since,
        )
    )
    assert result.status is EnumReaderStatus.OK
    assert result.lines[1:] == (CLAIM, RULING, ACK)
    assert read.requests == [
        ModelPointQuery(query="open-rulings", lane="lane-a", since=since)
    ]


def test_error_chain_missing_state_reads_unreadable_with_the_cause_in_the_reason() -> (
    None
):
    reader, _ = reader_for(
        node(FakeRulingReader(WorkLedgerMissingStateError(("x.work_ledger_latest",))))
    )
    result = reader.handle(
        ModelReaderRequest(
            reader="git-admission-ruling-reread",
            query=EnumReaderQuery.RULING_SINCE,
            lane="lane-a",
        )
    )
    assert result.status is EnumReaderStatus.UNREADABLE
    assert result.lines == ()
    assert result.reason.startswith(
        "node-read-failed-refused-missing-state-x-work-ledger-latest"
    )


def test_failure_reason_names_a_timeout_and_a_bus_refusal() -> None:
    assert failure_reason("bus-session-failed:TimeoutError:").startswith(
        "node-read-failed-timeout-"
    )
    bus = (
        "bus-session-failed:WorkLedgerQueryError:Ledger node refused the request: "
        "missing_state: omninode_internal.idx_work_ledger_rows_ts not found"
    )
    assert failure_reason(bus).startswith("node-read-failed-refused-missing-state-")
    assert (
        failure_reason("read-command-exit-2") == "node-read-failed-read-command-exit-2"
    )


def test_cli_ruling_since_and_ruling_on(
    capsys: pytest.CaptureFixture[str], tmp_path: Any
) -> None:
    overlay_file = tmp_path / "overlay.yaml"
    overlay_file.write_text(
        "moved_readers: [git-admission-ruling-reread]\nmax_watermark_age_seconds: 900\n"
        "page_size: 200\nmax_pages: 5\nroute: {kind: inmemory}\n"
        "parity: {receipt_lane: work-ledger-parity, window_hours: 48}\n"
        "events: {journal_env: ONEX_LEDGER_READER_JOURNAL}\n"
    )
    env = {"ONEX_LEDGER_READER_OVERLAY": str(overlay_file)}
    read = NodePointRead(node(FakeRulingReader()))
    code = main(
        [
            "--reader",
            "git-admission-ruling-reread",
            "--query",
            "ruling-since",
            "--lane",
            "lane-a",
        ],
        environ=env,
        point_read=_Fresh(read),
    )
    out = capsys.readouterr()
    assert code == 0, out.err
    assert out.out.splitlines()[1:] == [CLAIM, RULING, ACK]
    code = main(
        [
            "--reader",
            "git-admission-ruling-reread",
            "--query",
            "ruling-on",
            "--at",
            "2026-12-05T20:30:00Z",
        ],
        environ=env,
        point_read=_Fresh(read),
    )
    assert code == 0
    assert read.requests[-1].row_ref == "2026-12-05T20:30:00Z"


class _Fresh:
    """The node answers with a watermark at the reader's own now, so the CLI's real clock reads it fresh."""

    def __init__(self, read: NodePointRead) -> None:
        self._read = read

    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        answer = self._read.read(query)
        return answer.model_copy(update={"watermark": datetime.now(UTC)})
