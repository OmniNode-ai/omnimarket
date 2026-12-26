# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent message projection writes one row per message and counts every message it cannot read."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_projection_agent_message.handlers.handler_agent_message_ingest import (
    HandlerAgentMessageIngest,
)
from omnimarket.nodes.node_projection_agent_message.handlers.handler_agent_message_tables import (
    AGENT_MESSAGE_COLUMNS,
    insert_statement,
)
from omnimarket.nodes.node_projection_agent_message.models.model_agent_message_delivery import (
    ModelAgentMessageDelivery,
    ModelAgentMessageIngestRequest,
)
from omnimarket.nodes.node_projection_agent_message.models.model_agent_message_row import (
    EnumAgentMessageRefusalReason,
    EnumAgentMessageRowStatus,
    ModelAgentMessageRow,
)
from omnimarket.nodes.node_projection_agent_message.projector_agent_message import (
    AgentMessageProjector,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.agent-message.v1"
BROKER_TIME = datetime(2026, 11, 24, 22, 17, 5, tzinfo=UTC)


def _wire(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "from": "claude-a",
        "to": "codex-b",
        "thread": "proof-2217",
        "kind": "message",
        "text": "synthetic proof message",
        "sent_at": "2026-11-24T22:17:00+00:00",
        "platform": "claude",
    }
    base.update(over)
    return base


def _delivery(
    payload: object = None,
    *,
    partition: int = 0,
    offset: int = 0,
    raw: bytes | None = None,
) -> ModelAgentMessageDelivery:
    return ModelAgentMessageDelivery(
        topic=TOPIC,
        partition=partition,
        offset=offset,
        broker_time=BROKER_TIME,
        payload=payload,
        raw=raw,
    )


class _Reader:
    def __init__(self, deliveries: list[ModelAgentMessageDelivery]) -> None:
        self._pending = list(deliveries)

    async def read_batch(self, max_count: int) -> list[ModelAgentMessageDelivery]:
        taken, self._pending = self._pending[:max_count], self._pending[max_count:]
        return taken


class _Store:
    """Keeps the first row for a (partition, offset), as the table's primary key does."""

    def __init__(self) -> None:
        self.rows: dict[tuple[int, int], ModelAgentMessageRow] = {}

    async def put(self, row: ModelAgentMessageRow) -> bool:
        key = (row.source_partition, row.source_offset)
        if key in self.rows:
            return False
        self.rows[key] = row
        return True


def _ingest(deliveries: list[ModelAgentMessageDelivery]) -> tuple[_Store, object]:
    store = _Store()
    handler = HandlerAgentMessageIngest(
        reader=_Reader(deliveries),
        store=store,
        projection=AgentMessageProjector(),
        registry=FakeAgentDirectory(),
    )
    result = asyncio.run(handler.handle(ModelAgentMessageIngestRequest(max_count=100)))
    return store, result


def test_a_readable_message_is_one_row_with_every_field() -> None:
    row = AgentMessageProjector().handle(_delivery(_wire(), partition=2, offset=41))
    assert row.status is EnumAgentMessageRowStatus.OK
    assert row.refusal_reason is None
    assert (row.from_agent, row.to_agent, row.thread) == (
        "claude-a",
        "codex-b",
        "proof-2217",
    )
    assert (row.kind, row.platform) == ("message", "claude")
    assert row.text == "synthetic proof message"
    assert row.sent_at == datetime(2026, 11, 24, 22, 17, tzinfo=UTC)
    assert row.broker_at == BROKER_TIME
    assert (row.source_partition, row.source_offset) == (2, 41)


def test_the_enveloped_wire_form_is_read_like_the_bare_one() -> None:
    row = AgentMessageProjector().handle(
        _delivery({"payload": {**_wire(), "event_id": "abc"}}, offset=1)
    )
    assert row.status is EnumAgentMessageRowStatus.OK
    assert row.from_agent == "claude-a"


def test_a_claimed_sender_is_never_marked_verified_before_the_proof_is_deployed() -> (
    None
):
    row = AgentMessageProjector().handle(_delivery(_wire(), offset=1))
    assert row.sender_verified is False


def test_a_dropped_message_is_a_counted_row_not_a_gap() -> None:
    store, result = _ingest([_delivery(None, offset=7)])
    assert list(store.rows) == [(0, 7)]
    row = store.rows[(0, 7)]
    assert row.status is EnumAgentMessageRowStatus.REFUSED
    assert row.refusal_reason is EnumAgentMessageRefusalReason.DROPPED
    assert result.refused == 1
    assert result.projected == 0


def test_an_unreadable_message_is_a_counted_row_that_keeps_what_was_read() -> None:
    store, result = _ingest([_delivery(None, offset=8, raw=b"\xff\xfenot json")])
    row = store.rows[(0, 8)]
    assert row.status is EnumAgentMessageRowStatus.REFUSED
    assert row.refusal_reason is EnumAgentMessageRefusalReason.UNREADABLE
    assert row.text is not None
    assert "not json" in row.text
    assert result.refused == 1


def test_a_message_the_model_refuses_is_counted_with_the_reason() -> None:
    bad = _wire(platform="nope")
    store, result = _ingest([_delivery(bad, offset=9)])
    row = store.rows[(0, 9)]
    assert row.status is EnumAgentMessageRowStatus.REFUSED
    assert row.refusal_reason is EnumAgentMessageRefusalReason.REFUSED
    assert row.refusal_detail is not None
    assert "platform" in row.refusal_detail
    assert result.refused == 1


def test_raw_bytes_are_decoded_when_no_payload_was_given() -> None:
    row = AgentMessageProjector().handle(
        _delivery(None, offset=3, raw=json.dumps(_wire()).encode())
    )
    assert row.status is EnumAgentMessageRowStatus.OK


def test_the_same_offset_delivered_twice_is_one_row() -> None:
    store, result = _ingest(
        [_delivery(_wire(), offset=5), _delivery(_wire(), offset=5)]
    )
    assert len(store.rows) == 1
    assert result.projected == 1
    assert result.duplicates == 1


def test_the_same_offset_on_two_partitions_is_two_rows() -> None:
    store, result = _ingest(
        [
            _delivery(_wire(text="first"), partition=0, offset=5),
            _delivery(_wire(text="second"), partition=1, offset=5),
        ]
    )
    assert sorted(store.rows) == [(0, 5), (1, 5)]
    assert store.rows[(0, 5)].text == "first"
    assert store.rows[(1, 5)].text == "second"
    assert result.duplicates == 0


def test_the_insert_keeps_the_first_row_for_a_partition_and_offset_in_sql() -> None:
    db = sqlite3.connect(":memory:")
    columns = ", ".join(f'"{c}"' for c in AGENT_MESSAGE_COLUMNS)
    db.execute(
        f'CREATE TABLE agent_messages ({columns}, PRIMARY KEY ("source_partition", "source_offset"))'
    )
    statement = insert_statement().replace("public.", "")
    placeholders = ", ".join("?" for _ in AGENT_MESSAGE_COLUMNS)
    assert "ON CONFLICT" in statement
    assert "DO NOTHING" in statement
    # sqlite uses ? where the statement uses $n
    import re

    sql = re.sub(r"\$\d+", "?", statement)
    assert sql.count("?") == len(AGENT_MESSAGE_COLUMNS) == placeholders.count("?")

    def row(partition: int, offset: int, text: str) -> list[object]:
        values: dict[str, object] = dict.fromkeys(AGENT_MESSAGE_COLUMNS)
        values.update(
            source_partition=partition,
            source_offset=offset,
            status="ok",
            text=text,
            sender_verified=0,
        )
        return [values[c] for c in AGENT_MESSAGE_COLUMNS]

    for args in (
        row(0, 5, "a"),
        row(0, 5, "b"),
        row(1, 5, "c"),
    ):
        db.execute(sql, args)
    stored = db.execute(
        "SELECT source_partition, source_offset, text FROM agent_messages ORDER BY 1, 2"
    ).fetchall()
    assert stored == [(0, 5, "a"), (1, 5, "c")]


# --- retract and upvote (OMN-26677): a control message names its target by message id in its text ----------------------


def _board_db() -> sqlite3.Connection:
    """The agent_messages table and the board view, built from the migration on SQLite."""
    import re
    from pathlib import Path

    node = (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_projection_agent_message/migrations"
    )
    raw = (node / "0000_create_agent_messages.sql").read_text()
    # The vendored reconciliation block holds Postgres-only DO and ALTER statements.
    raw = re.sub(
        r"-- ---- BEGIN OMN-15376 shape reconciliation.*?-- ---- END OMN-15376 shape reconciliation[^\n]*",
        "",
        raw,
        flags=re.DOTALL,
    )
    text = re.sub(r"--[^\n]*", "", raw)
    text = (
        text.replace("public.", "")
        .replace("CREATE OR REPLACE VIEW", "CREATE VIEW")
        .replace("TIMESTAMPTZ", "TEXT")
        .replace("VARCHAR(200)", "TEXT")
        .replace("VARCHAR(16)", "TEXT")
        .replace("BIGINT", "INTEGER")
        .replace("DEFAULT NOW()", "DEFAULT ''")
    )
    conn = sqlite3.connect(":memory:")
    conn.executescript(text)
    return conn


def _unique_message_index(conn: sqlite3.Connection) -> None:
    """Run the message-id migration's index on the SQLite table."""
    import re
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_projection_agent_message/migrations"
        / "0002_agent_messages_one_row_per_message.sql"
    )
    text = re.sub(r"--[^\n]*", "", path.read_text())
    conn.executescript(text.replace("ON public.", "ON "))


def _put(conn: sqlite3.Connection, row: ModelAgentMessageRow) -> None:
    sql = (
        insert_statement().replace("RETURNING source_offset", "").replace("public.", "")
    )
    import re

    conn.execute(
        re.sub(r"\$\d+", "?", sql),
        [
            v.isoformat()
            if isinstance(v, datetime)
            else (v.value if hasattr(v, "value") else v)
            for v in (getattr(row, c) for c in AGENT_MESSAGE_COLUMNS)
        ],
    )


def _board(conn: sqlite3.Connection) -> dict[str, tuple[str, int]]:
    cursor = conn.execute(
        "SELECT message_id, thread, vote_count FROM agent_message_board WHERE status = 'ok'"
    )
    return {r[0]: (r[1], r[2]) for r in cursor.fetchall()}


@pytest.mark.parametrize("kind", ["retract", "upvote"])
def test_a_retract_or_upvote_is_a_readable_row_that_names_its_target(
    kind: str,
) -> None:
    row = AgentMessageProjector().handle(
        _delivery(_wire(kind=kind, text="m-1", message_id="c-1"))
    )
    assert row.status is EnumAgentMessageRowStatus.OK
    assert row.kind == kind
    assert row.message_id == "c-1"
    assert row.target_message_id == "m-1"


def test_a_plain_message_keeps_its_message_id_and_has_no_target() -> None:
    row = AgentMessageProjector().handle(_delivery(_wire(message_id="m-1")))
    assert row.message_id == "m-1"
    assert row.target_message_id is None


def test_a_kind_outside_the_known_set_is_still_refused() -> None:
    row = AgentMessageProjector().handle(_delivery(_wire(kind="shout")))
    assert row.status is EnumAgentMessageRowStatus.REFUSED


def test_a_message_retracted_by_its_sender_is_hidden_and_by_another_agent_is_not() -> (
    None
):
    handler = AgentMessageProjector()
    conn = _board_db()
    stream = [
        _wire(message_id="m-1", text="mine"),
        _wire(message_id="m-2", text="also mine"),
        _wire(message_id="c-1", kind="retract", text="m-1"),
        _wire(message_id="c-2", kind="retract", text="m-2", **{"from": "codex-b"}),
    ]
    for offset, wire in enumerate(stream):
        _put(conn, handler.handle(_delivery(wire, offset=offset)))
    assert set(_board(conn)) == {"m-2"}


def test_a_vote_count_is_one_per_voting_agent_and_control_rows_are_not_listed() -> None:
    handler = AgentMessageProjector()
    conn = _board_db()
    stream = [
        _wire(message_id="m-1"),
        _wire(message_id="u-1", kind="upvote", text="m-1", **{"from": "codex-b"}),
        _wire(message_id="u-2", kind="upvote", text="m-1", **{"from": "codex-b"}),
        _wire(message_id="u-3", kind="upvote", text="m-1", **{"from": "glm-a"}),
    ]
    for offset, wire in enumerate(stream):
        _put(conn, handler.handle(_delivery(wire, offset=offset)))
    assert _board(conn) == {"m-1": ("proof-2217", 2)}


def test_a_retract_that_arrives_before_its_target_still_hides_it() -> None:
    handler = AgentMessageProjector()
    conn = _board_db()
    _put(
        conn,
        handler.handle(
            _delivery(_wire(message_id="c-1", kind="retract", text="m-1"), offset=0)
        ),
    )
    _put(conn, handler.handle(_delivery(_wire(message_id="m-1"), offset=1)))
    assert _board(conn) == {}


def test_a_refused_row_stays_on_the_board_so_the_count_survives() -> None:
    handler = AgentMessageProjector()
    conn = _board_db()
    _put(conn, handler.handle(_delivery(None, offset=0)))
    rows = conn.execute(
        "SELECT refusal_reason FROM agent_message_board WHERE status = 'refused'"
    ).fetchall()
    assert rows == [("dropped",)]


def test_the_same_message_sent_twice_is_one_row_and_the_first_is_kept() -> None:
    """OMN-28236: a resend is a second record at a new offset carrying the same message id."""
    handler = AgentMessageProjector()
    conn = _board_db()
    _unique_message_index(conn)
    stream = [
        _wire(message_id="m-1", text="first"),
        _wire(message_id="m-1", text="first", sent_at="2026-11-24T22:18:00+00:00"),
        _wire(message_id="m-1", text="other sender", **{"from": "codex-b"}),
        _wire(message_id="m-2", text="next"),
        _wire(text="no id"),
        _wire(text="no id"),
    ]
    for offset, wire in enumerate(stream):
        _put(conn, handler.handle(_delivery(wire, offset=offset)))
    stored = conn.execute(
        "SELECT source_offset FROM agent_messages ORDER BY source_offset"
    ).fetchall()
    assert stored == [(0,), (2,), (3,), (4,), (5,)]


def test_two_refused_records_are_both_counted_under_the_message_index() -> None:
    handler = AgentMessageProjector()
    conn = _board_db()
    _unique_message_index(conn)
    for offset in (0, 1):
        _put(conn, handler.handle(_delivery(None, offset=offset)))
    assert conn.execute("SELECT COUNT(*) FROM agent_messages").fetchone() == (2,)
