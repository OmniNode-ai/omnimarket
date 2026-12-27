# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28328 AC3: one row per delivered reading, every stored one on the snapshot topic, the newest one read back."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.criterion_reading import (
    ModelCriterionReadingPublishResult,
    ModelCriterionReadingRequest,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.handlers.handler_criterion_reading_publish import (
    HandlerCriterionReadingPublish,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.runtime_criterion_reading_publish import (
    record,
)
from omnimarket.nodes.node_projection_criterion_reading.handlers.handler_criterion_reading_writer import (
    COLUMNS,
    KEY_COLUMNS,
    CriterionReadingProjectionWriter,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    read_criterion_readings,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.snapshot_publisher import encode_snapshot_delta

pytestmark = pytest.mark.unit

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_projection_criterion_reading"
)
HASH = "a" * 64
LANE = "q-second-worker"
CLAIM = f"2026-12-26T10:00:00Z | CLAIM | lane={LANE} | ticket=OMN-1 | run=run-1 | x"


class _Db:
    """The writer's own SQL run by sqlite, whose $n parameters are named ones."""

    def __init__(self) -> None:
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("ATTACH ':memory:' AS omninode_internal")
        self.conn.execute(
            f"CREATE TABLE omninode_internal.criterion_readings ({', '.join(COLUMNS)}, "
            f"PRIMARY KEY ({', '.join(KEY_COLUMNS)}))"
        )

    def execute_sync(self, sql: str, args: tuple[Any, ...] = ()) -> list[Any]:
        table = "omninode_internal.criterion_readings"
        return self.conn.execute(sql.format(t=table), args).fetchall()

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        bound = {
            str(i + 1): a.isoformat() if isinstance(a, datetime) else a
            for i, a in enumerate(args)
        }
        return [dict(r) for r in self.conn.execute(sql, bound).fetchall()]

    def count(self) -> int:
        (n,) = self.conn.execute(
            "SELECT COUNT(*) FROM omninode_internal.criterion_readings"
        ).fetchone()
        return int(n)


class _Bus:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes, bytes]] = []

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.sent.append((topic, key, value))


class _Ledger:
    def __init__(self, *rows: str) -> None:
        self._rows = rows

    def rows(self, **_: Any) -> tuple[str, ...]:
        return self._rows

    def open_claims(self, **_: Any) -> tuple[str, ...]:
        return ()


class _Writer(CriterionReadingProjectionWriter):
    def __init__(self, db: _Db) -> None:
        super().__init__()
        self._db_double = db
        self.snapshots: list[tuple[bytes, bytes]] = []
        self.snapshot_topics: list[str] = []

    @property
    def db(self) -> Any:
        return self._db_double

    async def publish_snapshot_delta(self, exposure: Any, **kw: Any) -> bool:
        message = encode_snapshot_delta(
            exposure, observed_at="2026-12-26T12:00:00+00:00", **kw
        )
        assert message is not None
        assert message.value is not None
        self.snapshots.append((message.key, message.value))
        self.snapshot_topics.append(exposure.topic)
        return True


def _request(**over: Any) -> ModelCriterionReadingRequest:
    body: dict[str, Any] = {
        "ticket_id": "OMN-1",
        "label": "AC4",
        "criterion_hash": HASH,
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": "b" * 40}],
        "running_path": "node_x",
        "running_line": "node_x answered ok",
        "command": "onex run-node node_x",
        "expected": {"comparison": "contains", "value": "ok"},
        "read_at": "2026-12-26T12:00:00Z",
        "reader_lane": LANE,
        "reader_run": "run-1",
    }
    return ModelCriterionReadingRequest.model_validate({**body, **over})


async def _record(
    bus: _Bus, request: ModelCriterionReadingRequest, *rows: str
) -> ModelCriterionReadingPublishResult:
    handler = HandlerCriterionReadingPublish()
    return await record(request, _Ledger(*(rows or (CLAIM,))), bus, handler)


async def _project(writer: _Writer, value: bytes, offset: int) -> None:
    meta = MessageMeta(partition=0, offset=offset, fallback_id=str(offset), topic="t")
    await writer.project_event("t", json.loads(value), meta)


def _published(writer: _Writer) -> list[bytes]:
    return [value for _, value in writer.snapshots]


async def test_the_same_reading_delivered_twice_is_one_row_under_one_key() -> None:
    bus, db = _Bus(), _Db()
    writer = _Writer(db)
    first = await _record(bus, _request())
    second = await _record(bus, _request())
    assert first.published
    assert first.correlation_id == second.correlation_id
    for offset, (_, _, value) in enumerate(bus.sent):
        await _project(writer, value, offset)
    assert db.count() == 1
    assert len(writer.snapshots) == 2
    assert writer.snapshots[0][0] == writer.snapshots[1][0]
    assert (
        json.loads(writer.snapshots[0][1])["row"]
        == json.loads(writer.snapshots[1][1])["row"]
    )


@pytest.mark.parametrize("arrival", [(0, 1), (1, 0)])
async def test_every_stored_reading_is_published_and_the_newest_is_read(
    arrival: tuple[int, int],
) -> None:
    bus, db = _Bus(), _Db()
    writer = _Writer(db)
    await _record(bus, _request())
    await _record(
        bus,
        _request(read_at="2026-12-26T13:00:00Z", verdict="not_met", reader_run="run-2"),
        CLAIM.replace("run=run-1", "run=run-2"),
    )
    for offset, index in enumerate(arrival):
        await _project(writer, bus.sent[index][2], offset)
    assert db.count() == 2
    assert (
        writer.snapshot_topics
        == [
            "onex.snapshot.projection.criterion-readings.v1",  # onex-topic-allow: the topic this test asserts
        ]
        * 2
    )
    assert len({key for key, _ in writer.snapshots}) == 2
    readings = read_criterion_readings("OMN-1", _published(writer))
    newest = max(readings, key=lambda r: r.read_at)
    assert len(readings) == 2
    assert newest.reader_run == "run-2"
    assert newest.label == "AC4"
    assert newest.reader_started_at == datetime(2026, 12, 26, 10, tzinfo=UTC)
    assert read_criterion_readings("OMN-2", _published(writer)) == ()


def test_the_closer_reads_the_topic_the_projection_publishes() -> None:
    closer = yaml.safe_load(
        (NODE_DIR.parent / "node_sprint_closer_effect/contract.yaml").read_text()
    )
    projection = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    (exposure,) = projection["projection_api"]["exposures"]
    declared = closer["env_dependencies"]["ONEX_SPRINT_CLOSER_CRITERION_READINGS_TOPIC"]
    assert declared["default"] == exposure["topic"]
    assert (
        projection["terminal_event"]
        == "onex.evt.omnimarket.projection-criterion-reading-applied.v1"
    )


def test_the_table_is_the_file_omnibase_infra_applies() -> None:
    body = (NODE_DIR / "migrations/0000_create_criterion_readings.sql").read_bytes()
    assert hashlib.sha256(body).hexdigest() == (
        "85a21fd05b68c023ab4910d11069ecc15edc5c2262c99b7bbd4fe4e2e84cd732"
    )


def test_the_control_columns_are_the_file_omnibase_infra_applies() -> None:
    body = (NODE_DIR / "migrations/0001_add_control_and_contradiction.sql").read_bytes()
    assert hashlib.sha256(body).hexdigest() == (
        "2ca886daa4357f67041627b5470f61e6f1753d694085732f366f8b91fb74133f"
    )
