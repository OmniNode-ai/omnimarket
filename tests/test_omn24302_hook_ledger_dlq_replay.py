# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24302: the hook ledger dead letters are replayed into the hook ledger writer.

The writer is the real one over an in-memory table that keeps its unique key, and
the dead letters are the envelopes the writer's own dead-letter route builds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from omnibase_infra.tools.contract_topic_extractor import ContractTopicExtractor
from pydantic import ValidationError

from omnimarket.handlers.projection_dlq_source import build_envelope_with_source
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers.handler_projection_dlq_redrive import (
    HandlerProjectionDlqRedrive,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    EnumHookReplayStop,
    EnumRedriveVerdict,
    ModelProjectionDlqRedriveRequest,
    QuarantineScanIncompleteError,
)
from omnimarket.nodes.node_projection_hook_ledger.handlers.handler_hook_ledger_projection import (
    HandlerHookLedgerProjection,
)
from omnimarket.nodes.node_projection_hook_ledger.models.model_hook_ledger_event import (
    derive_event_sha,
)
from omnimarket.projection.envelope import unwrap_envelope

pytestmark = pytest.mark.unit

CANONICAL = "onex.evt.omniclaude.tool-executed.v1"
WIRE = f"tenant-acme.{CANONICAL}"
BASE = datetime(2026, 12, 31, tzinfo=UTC)


def _record(n: int) -> dict[str, Any]:
    body = {"emitted_at": (BASE + timedelta(seconds=n)).isoformat(), "n": n}
    return {
        "payload": body,
        "envelope_id": str(UUID(int=n + 1)),
        "metadata": {"tags": {"event_id": derive_event_sha(CANONICAL, body)}},
    }


def _letter(n: int, *, topic: str = WIRE) -> bytes:
    data = unwrap_envelope(json.dumps(_record(n)).encode())
    assert data is not None
    meta = MessageMeta(partition=0, offset=n, fallback_id="f", topic=topic)
    return json.dumps(
        build_envelope_with_source(
            meta,
            original_message=data,
            failure_reason="poison projection error",
            handler="HandlerHookLedgerProjection",
            correlation_id="c",
        ),
        default=str,
    ).encode()


class _Reader:
    def __init__(self, values: list[bytes], *, short: bool = False) -> None:
        self.values, self.short = values, short
        self.topics: list[str] = []

    async def read_records(self, topic: str) -> Any:
        self.topics.append(topic)
        for offset, value in enumerate(self.values):
            yield 0, offset, value
        if self.short:
            raise QuarantineScanIncompleteError("short")


class _Table:
    """The writer's database: the unique key, and the reads the replay makes."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.order: list[datetime] = []
        self.down = False

    async def execute(
        self, sql: str, *args: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        if sql.lstrip().startswith("SELECT"):
            assert tenant == args[0]
            column = "event_sha" if "event_sha = ANY" in sql else "envelope_id"
            return [
                row
                for row in self.rows.values()
                if row["tenant_id"] == tenant and row[column] in args[1]
            ]
        assert sql.lstrip().startswith("INSERT")
        if self.down:
            raise ConnectionError("database is down")
        key = (args[0], args[1])
        if key in self.rows:
            return []
        self.rows[key] = {
            "tenant_id": args[0],
            "event_sha": args[1],
            "occurred_at": args[3],
            "envelope_id": args[6],
        }
        self.order.append(args[3])
        return [self.rows[key]]


class _Writer(HandlerHookLedgerProjection):
    """The real writer over the in-memory table: nothing to open or close."""

    async def open_for_replay(self, db_tables: Any) -> None:
        assert [t["name"] for t in db_tables] == ["hook_events"]

    async def close_after_replay(self) -> None:
        return None


def _writer(table: _Table, published: list[str]) -> _Writer:
    writer = _Writer.__new__(_Writer)
    writer._load_contract()

    async def publish(topic: str, value: bytes) -> None:
        published.append(topic)

    vars(writer).update(_db=table, _publish_fn=publish)
    return writer


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def read(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _handler(
    reader: _Reader,
    table: _Table,
    published: list[str] | None = None,
    clock: _Clock | None = None,
) -> HandlerProjectionDlqRedrive:
    writer = _writer(table, published if published is not None else [])
    time_source = clock or _Clock()
    return HandlerProjectionDlqRedrive(
        quarantine_reader=lambda: reader,
        hook_writer=lambda: writer,
        clock=time_source.read,
        sleep=time_source.sleep,
    )


def _write(tmp_path: Path, **more: Any) -> ModelProjectionDlqRedriveRequest:
    return ModelProjectionDlqRedriveRequest(
        hook_ledger=True,
        write=True,
        rate_per_second=100,
        stop_file=str(tmp_path / "STOP"),
        **more,
    )


def _letters(count: int = 600, duplicates: int = 4) -> list[bytes]:
    # newest first on the topic, so that oldest-first is the replay's own doing
    values = [_letter(n) for n in reversed(range(count))]
    return values + values[:duplicates]


async def test_dry_run_is_the_default_and_writes_nothing() -> None:
    table, published = _Table(), []
    reader = _Reader(_letters())
    result = await _handler(reader, table, published).handle(
        ModelProjectionDlqRedriveRequest(hook_ledger=True)
    )
    report = result.hook_replay
    assert report is not None
    assert reader.topics == ["onex.dlq.omnimarket.projection-hook-ledger-malformed.v1"]
    assert (report.records_read, report.replayable, report.duplicates) == (604, 600, 4)
    assert (report.present_before, report.absent_before) == (0, 600)
    assert result.verdict is EnumRedriveVerdict.DRY_RUN
    assert table.rows == {}
    assert published == []


async def test_trial_stop_switch_rest_and_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, published = _Table(), []
    handler = _handler(_Reader(_letters()), table, published)

    trial = (await handler.handle(_write(tmp_path, limit=50))).hook_replay
    assert trial is not None
    assert (trial.inserted, trial.not_attempted) == (50, 550)
    assert trial.stop_reason is EnumHookReplayStop.LIMIT
    assert table.order == sorted(table.order)
    assert table.order[0] == BASE

    stop = tmp_path / "STOP"
    original = table.execute

    async def stop_after_nineteen(sql: str, *args: Any, **kw: Any) -> Any:
        rows = await original(sql, *args, **kw)
        if len(table.rows) == 69:
            stop.touch()
        return rows

    monkeypatch.setattr(table, "execute", stop_after_nineteen)
    halted = (await handler.handle(_write(tmp_path))).hook_replay
    assert halted is not None
    assert (halted.inserted, halted.already_there, halted.not_attempted) == (
        19,
        50,
        531,
    )
    assert halted.stop_reason is EnumHookReplayStop.STOP_SWITCH

    monkeypatch.setattr(table, "execute", original)
    stop.unlink()
    rest = await handler.handle(_write(tmp_path))
    assert rest.hook_replay is not None
    assert (rest.hook_replay.inserted, rest.hook_replay.present_after) == (531, 600)
    assert rest.verdict is EnumRedriveVerdict.REDRIVEN
    assert table.order == sorted(table.order)

    again = (await handler.handle(_write(tmp_path))).hook_replay
    assert again is not None
    assert (again.inserted, again.already_there, len(table.rows)) == (0, 600, 600)
    assert set(published) == {"onex.evt.omnimarket.projection-hook-ledger-applied.v1"}
    assert len(published) == 600


async def test_oldest_first_is_by_event_time_not_source_offset(tmp_path: Path) -> None:
    # source offsets run against the event times, so only the time sort passes
    values = []
    for n, source_offset in ((9, 1), (2, 500), (5, 250)):
        letter = json.loads(_letter(n))
        letter["source_offset"] = source_offset
        values.append(json.dumps(letter).encode())
    table = _Table()
    await _handler(_Reader(values), table).handle(_write(tmp_path))
    assert table.order == [BASE + timedelta(seconds=n) for n in (2, 5, 9)]


async def test_rows_keep_the_topic_tenant_and_the_event_time(tmp_path: Path) -> None:
    table = _Table()
    await _handler(_Reader([_letter(7)]), table).handle(_write(tmp_path))
    (row,) = table.rows.values()
    assert row["tenant_id"] == "acme"
    assert row["occurred_at"] == BASE + timedelta(seconds=7)


async def test_rate_spaces_the_writes(tmp_path: Path) -> None:
    clock = _Clock()
    request = _write(tmp_path).model_copy(update={"rate_per_second": 2.0})
    await _handler(_Reader(_letters(21, 0)), _Table(), clock=clock).handle(request)
    assert clock.now == pytest.approx(10.0)


async def test_five_errors_in_a_row_stop_the_run(tmp_path: Path) -> None:
    table = _Table()
    table.down = True
    report = (
        await _handler(_Reader(_letters(20, 0)), table).handle(_write(tmp_path))
    ).hook_replay
    assert report is not None
    assert (report.failed, report.not_attempted) == (5, 15)
    assert report.stop_reason is EnumHookReplayStop.CONSECUTIVE_ERRORS


async def test_refused_letters_are_counted_and_not_written(tmp_path: Path) -> None:
    cut = json.loads(_letter(1))
    cut["original_message_truncated"] = True
    bare = json.loads(_letter(2))
    del bare["source_offset"]
    untimed = json.loads(_letter(3))
    del untimed["original_message"]["emitted_at"]
    values = [
        json.dumps(cut).encode(),
        json.dumps(bare).encode(),
        json.dumps(untimed).encode(),
        _letter(4, topic=CANONICAL),
        b"not json",
        _letter(5),
    ]
    table = _Table()
    result = await _handler(_Reader(values), table).handle(_write(tmp_path))
    assert result.hook_replay is not None
    assert result.hook_replay.refused == {
        "truncated": 1,
        "no_source_coordinates": 1,
        "writer_refused": 1,
        "not_a_hook_wire_topic": 1,
        "unreadable": 1,
    }
    assert len(table.rows) == 1
    assert result.verdict is EnumRedriveVerdict.PARTIAL


async def test_a_short_read_of_the_topic_writes_nothing(tmp_path: Path) -> None:
    table = _Table()
    report = (
        await _handler(_Reader(_letters(3, 0), short=True), table).handle(
            _write(tmp_path)
        )
    ).hook_replay
    assert report is not None
    assert report.stop_reason is EnumHookReplayStop.SCAN_INCOMPLETE
    assert table.rows == {}
    assert report.not_attempted == 3


async def test_compare_counts_a_hook_event_id_held_under_another_body() -> None:
    table = _Table()
    table.rows[("acme", "0" * 64)] = {
        "tenant_id": "acme",
        "event_sha": "0" * 64,
        "envelope_id": str(UUID(int=2)),
    }
    report = (
        await _handler(_Reader([_letter(1)]), table).handle(
            ModelProjectionDlqRedriveRequest(hook_ledger=True)
        )
    ).hook_replay
    assert report is not None
    assert report.same_event_id_other_body == 1


def test_a_write_names_a_stop_file() -> None:
    with pytest.raises(ValidationError, match="stop_file"):
        ModelProjectionDlqRedriveRequest(hook_ledger=True, write=True)
    with pytest.raises(ValidationError):
        ModelProjectionDlqRedriveRequest(limit=1)


async def test_the_writer_never_opens_its_own_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_DATABASE_TOPOLOGY_PROFILE", raising=False)
    writer = _writer(_Table(), [])
    vars(writer).update(_db_by_binding={}, _standalone_db_tables=())
    with pytest.raises(RuntimeError, match="ONEX_DATABASE_TOPOLOGY_PROFILE"):
        await HandlerHookLedgerProjection.open_for_replay(
            writer, ({"name": "hook_events", "database_ref": "application"},)
        )


def test_the_dead_letter_topic_retention_is_declared() -> None:
    nodes = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
    entries = ContractTopicExtractor().extract(nodes / "node_projection_hook_ledger")
    (declared,) = [
        e
        for e in entries
        if e.topic == "onex.dlq.omnimarket.projection-hook-ledger-malformed.v1"
    ]
    assert dict(declared.kafka_config or {}) == {"retention.ms": "604800000"}
