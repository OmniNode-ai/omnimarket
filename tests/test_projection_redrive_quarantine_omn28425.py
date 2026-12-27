# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay of quarantined records into the projection that refused them (OMN-28425).

The record shapes are the ones omnibase_infra writes, read at its dev commit
7503178bb:

* ``node_dlq_replay_effect/engine_dlq_replay.py:1228``
  ``build_quarantine_payload``: ``original_topic`` plus ``original_payload``,
  the whole dead letter, whose ``original_message.value`` is the source record.
  The dead letter is built at ``event_bus/mixin_kafka_dlq.py:359``.
* ``engine_dlq_replay.py:1252`` ``build_unparseable_quarantine_payload``: the
  record's bytes, base64.
* ``runtime/auto_wiring/handler_wiring.py:4463``: the projection failure
  envelope, which reaches the quarantine topic when a contract names no
  dead-letter topic.

The writers are the real ones; only their database is a double.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import yaml
from aiokafka import TopicPartition
from pydantic import ValidationError

from omnimarket.enums.enum_dod_criterion_verdict import EnumDodCriterionVerdict
from omnimarket.models.model_dod_criterion_result import ModelDodCriterionResult
from omnimarket.models.model_dod_verify_completed_event import (
    ModelDodVerifyCompletedEvent,
)
from omnimarket.models.model_dod_verify_state import EnumDodVerifyStatus
from omnimarket.models.model_usage_call_event import ModelUsageCallEvent
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers import _kafka_readers
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_boundary import (
    ContractProjection,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers.handler_projection_dlq_redrive import (
    HandlerProjectionDlqRedrive,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    EnumRedriveVerdict,
    ModelProjectionDlqRedriveRequest,
    ModelQuarantineProjectionCounts,
    ModelQuarantineReplayReport,
    QuarantineScanIncompleteError,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
DOD_TOPIC = "onex.evt.omnimarket.dod-verify-completed.v1"
USAGE_TOPIC = "onex.evt.omniintelligence.llm-call-completed.v1"
OTHER_TOPIC = "onex.evt.omnimarket.some-other-event.v1"
DOD = "node_projection_dod_verdict"
USAGE = "node_projection_usage_by_model_day"
DELEGATION = "node_projection_delegation"
RUNS = "dod_verify_runs"
CRITERIA = "dod_verify_criterion_verdicts"
CALLS = "usage_by_model_day_calls"


def _verdict(ticket: str = "OMN-1") -> dict[str, Any]:
    """The verdict as node_dod_verify's own event model serialises it."""
    at = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
    return ModelDodVerifyCompletedEvent(
        correlation_id=UUID("d4396b48-e783-4523-98b1-5f795b5f7b51"),
        ticket_id=ticket,
        status=EnumDodVerifyStatus.FAILED,
        started_at=at,
        completed_at=at,
        total_checks=2,
        failed_count=2,
        criterion_results=(
            ModelDodCriterionResult(
                criterion_label="AC1", verdict=EnumDodCriterionVerdict.FAILED
            ),
            ModelDodCriterionResult(
                criterion_label="AC2", verdict=EnumDodCriterionVerdict.UNPROVEN
            ),
        ),
    ).model_dump(mode="json")


def _call(call_id: str = "call-1") -> dict[str, Any]:
    return ModelUsageCallEvent(
        call_id=call_id,
        model_name="model-1",
        tenant_id="tenant-1",
        timestamp=datetime(2026, 12, 26, 9, 0, tzinfo=UTC),
        prompt_tokens=12,
        completion_tokens=3,
        estimated_cost_usd=0.001,
    ).model_dump(mode="json")


def _quarantined(topic: str, event: dict[str, Any], **dead_letter: Any) -> bytes:
    letter: dict[str, Any] = {
        "original_topic": topic,
        "original_message": {
            "message_id": "0b0f3c56-2f9e-4d0c-9c55-3b1d5f1a0a01",
            "key": None,
            "value": json.dumps({"payload": event}),
            "offset": "41",
            "partition": 0,
        },
        "failure_reason": "UndefinedTableError: relation does not exist",
        "correlation_id": "d4396b48-e783-4523-98b1-5f795b5f7b51",
        "retry_count": 5,
        "error_type": "UndefinedTableError",
        **dead_letter,
    }
    return json.dumps(
        {
            "quarantine_class": "parsed_dlq_record",
            "quarantined_by": "node_dlq_replay_effect",
            "reason": "max replay count reached",
            "original_topic": topic,
            "source_dlq_topic": "onex.dlq.omnibase-infra.events.v1",
            "source_dlq_offset": 7,
            "source_dlq_partition": 0,
            "original_payload": letter,
        }
    ).encode()


def _projection_envelope(topic: str, event: dict[str, Any]) -> bytes:
    return json.dumps(
        {
            "original_message": {**event, "_db": "<object>"},
            "failure_reason": "UndefinedTableError: relation does not exist",
            "failure_class": "consumer_error",
            "correlation_id": "d4396b48-e783-4523-98b1-5f795b5f7b51",
            "handler": "node_projection",
            "quarantine_fallback": True,
            "source_topic": topic,
            "source_partition": 0,
            "source_offset": 9,
        }
    ).encode()


def _unparseable(raw: bytes) -> bytes:
    return json.dumps(
        {
            "quarantine_class": "unparseable_dlq_record",
            "reason": "DLQ record could not be parsed",
            "original_raw_value_encoding": "base64",
            "original_raw_value_b64": base64.b64encode(raw).decode("ascii"),
        }
    ).encode()


class FakeQuarantine:
    def __init__(self, values: list[bytes], *, cut_short: bool = False) -> None:
        self.values = values
        self.cut_short = cut_short
        self.topics: list[str] = []

    async def read_records(self, topic: str) -> AsyncIterator[tuple[int, int, bytes]]:
        self.topics.append(topic)
        for offset, value in enumerate(self.values):
            yield 0, offset, value
        if self.cut_short:
            raise QuarantineScanIncompleteError("the broker stopped answering")


class UsageStore:
    """The statements the usage writer and its count read issue, on one set."""

    def __init__(self) -> None:
        self.calls: set[str] = set()
        self.inserts = 0
        self.tenants: list[str] = []
        self.pool = self

    async def connect(self) -> None:
        """Nothing to open in this double."""

    async def close(self) -> None:
        """Nothing to close in this double."""

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[UsageStore]:
        yield self

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(self, sql: str, *args: Any) -> None:
        if "set_config" in sql:
            self.tenants.append(args[1])

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "count(*)" in sql:
            return len(self.calls & {k["call_id"] for k in json.loads(args[0])})
        return False

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "INSERT INTO public.usage_by_model_day_calls" in sql:
            self.inserts += 1
            if args[0] in self.calls:
                return []
            self.calls.add(args[0])
            return [{"call_id": args[0]}]
        return [{"model_id": "model-1", "cost_tier_name": "not_tier_routed"}]


class DodStore:
    def __init__(self, *, criteria_table: bool = True) -> None:
        self.runs: set[tuple[str, str]] = set()
        self.criteria: set[tuple[str, str, str]] = set()
        self.criteria_table = criteria_table
        self.writes = 0
        self.pool = self

    async def connect(self) -> None:
        """Nothing to open in this double."""

    async def close(self) -> None:
        """Nothing to close in this double."""

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[DodStore]:
        yield self

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.writes += 1
        if "jsonb_to_recordset" in sql:
            if not self.criteria_table:
                raise RuntimeError("relation does not exist")
            for row in json.loads(args[0]):
                self.criteria.add(
                    (row["ticket_id"], row["correlation_id"], row["criterion_label"])
                )
            return []
        self.runs.add((args[0], str(args[1])))
        return [
            {
                "ticket_id": args[0],
                "correlation_id": args[1],
                "completed_at": args[2],
                "outcome": args[15],
                "outcome_refusal": args[16],
            }
        ]

    async def fetchval(self, sql: str, *args: Any) -> int:
        wanted = {
            (row["ticket_id"], row["correlation_id"]) for row in json.loads(args[0])
        }
        if CRITERIA in sql:
            if not self.criteria_table:
                raise RuntimeError("relation does not exist")
            return sum(row[:2] in wanted for row in self.criteria)
        return len(self.runs & wanted)


def _handler(
    monkeypatch: pytest.MonkeyPatch,
    values: list[bytes],
    *,
    usage: UsageStore | None = None,
    dod: DodStore | None = None,
    cut_short: bool = False,
) -> HandlerProjectionDlqRedrive:
    stores = {USAGE: usage or UsageStore(), DOD: dod or DodStore()}

    def load(spec: Mapping[str, Any]) -> Any:
        if spec["node"] not in stores:  # no record here reaches this writer
            return object()
        projection = ContractProjection(spec)
        writer = projection._writer
        monkeypatch.setattr(writer, "_db", stores[spec["node"]])
        monkeypatch.setattr(writer, "publish_snapshot_delta", AsyncMock())
        return projection

    reader = FakeQuarantine(values, cut_short=cut_short)
    return HandlerProjectionDlqRedrive(
        quarantine_reader=lambda: reader, projection_loader=load
    )


async def _run(
    handler: HandlerProjectionDlqRedrive, **request: Any
) -> tuple[EnumRedriveVerdict, ModelQuarantineReplayReport]:
    result = await handler.handle(
        ModelProjectionDlqRedriveRequest(from_quarantine=True, **request)
    )
    assert result.quarantine is not None
    return result.verdict, result.quarantine


def _counts(
    report: ModelQuarantineReplayReport, projection: str
) -> ModelQuarantineProjectionCounts:
    return next(c for c in report.projections if c.projection == projection)


def _both() -> list[bytes]:
    return [
        _quarantined(DOD_TOPIC, _verdict()),
        _quarantined(USAGE_TOPIC, _call()),
    ]


async def test_without_write_it_only_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    usage, dod = UsageStore(), DodStore()
    verdict, report = await _run(_handler(monkeypatch, _both(), usage=usage, dod=dod))
    assert verdict is EnumRedriveVerdict.DRY_RUN
    assert (usage.inserts, dod.writes) == (0, 0)
    assert report.write is False
    assert report.records_read == 2
    assert _counts(report, DOD).replayable == 1
    assert _counts(report, DOD).present_before == {RUNS: 0, CRITERIA: 0}
    assert _counts(report, DOD).present_after is None
    assert _counts(report, USAGE).present_before == {CALLS: 0}
    assert _counts(report, USAGE).replayed == 0
    assert usage.tenants == ["tenant-1"]


async def test_write_replays_into_the_refusing_projection_with_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage, dod = UsageStore(), DodStore()
    verdict, report = await _run(
        _handler(monkeypatch, _both(), usage=usage, dod=dod), write=True
    )
    assert verdict is EnumRedriveVerdict.REDRIVEN
    assert _counts(report, DOD).present_before == {RUNS: 0, CRITERIA: 0}
    assert _counts(report, DOD).present_after == {RUNS: 1, CRITERIA: 2}
    assert _counts(report, USAGE).present_before == {CALLS: 0}
    assert _counts(report, USAGE).present_after == {CALLS: 1}

    _, again = await _run(
        _handler(monkeypatch, _both(), usage=usage, dod=dod), write=True
    )
    assert _counts(again, DOD).present_before == {RUNS: 1, CRITERIA: 2}
    assert _counts(again, DOD).present_after == {RUNS: 1, CRITERIA: 2}
    assert _counts(again, USAGE).present_after == {CALLS: 1}


async def test_a_record_quarantined_twice_is_replayed_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage = UsageStore()
    _, report = await _run(
        _handler(monkeypatch, [_quarantined(USAGE_TOPIC, _call())] * 3, usage=usage),
        write=True,
    )
    counts = _counts(report, USAGE)
    assert (counts.records, counts.replayable, counts.duplicates) == (3, 1, 2)
    assert usage.inserts == 1


async def test_a_refused_write_is_counted_and_named_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usage, dod = UsageStore(), DodStore(criteria_table=False)
    verdict, report = await _run(
        _handler(monkeypatch, _both(), usage=usage, dod=dod), write=True
    )
    assert verdict is EnumRedriveVerdict.PARTIAL
    assert _counts(report, DOD).failed == 1
    assert _counts(report, DOD).count_error
    assert _counts(report, DOD).present_after is None
    assert _counts(report, USAGE).replayed == 1
    assert [(n.offset, n.topic) for n in report.named] == [(0, DOD_TOPIC)]
    assert "relation does not exist" in report.named[0].reason


async def test_every_record_is_counted_and_none_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = [
        b"not json",
        b'{"something": "else"}',
        _quarantined(OTHER_TOPIC, {"a": 1}),
        _quarantined(USAGE_TOPIC, {"model_id": "no timestamp"}),
        _quarantined(USAGE_TOPIC, _call(), redacted_fields=["value.api_key"]),
        _unparseable(b"\xff\x00"),
        _unparseable(_projection_envelope(USAGE_TOPIC, _call("call-2"))),
        _projection_envelope(DOD_TOPIC, _verdict("OMN-2")),
        _quarantined(DOD_TOPIC, {**_verdict("OMN-3"), "dry_run": True}),
    ]
    verdict, report = await _run(_handler(monkeypatch, values), write=True)
    assert verdict is EnumRedriveVerdict.PARTIAL
    assert report.records_read == len(values)
    assert report.unreadable == 5
    assert report.no_writer_by_topic == {OTHER_TOPIC: 1}
    assert _counts(report, USAGE).replayed == 1
    assert _counts(report, DOD).replayed == 1
    assert _counts(report, DOD).declined == 1
    accounted = (
        report.unreadable
        + sum(report.no_writer_by_topic.values())
        + sum(c.records for c in report.projections)
    )
    assert accounted == report.records_read
    assert sorted(n.offset for n in report.named) == [0, 1, 2, 3, 4, 5]


async def test_a_scan_that_stops_early_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    verdict, report = await _run(
        _handler(monkeypatch, _both(), cut_short=True), write=True
    )
    assert report.scan_complete is False
    assert verdict is EnumRedriveVerdict.PARTIAL
    assert _counts(report, USAGE).replayed == 1


@pytest.mark.parametrize(
    "request_fields",
    [{"write": True}, {"from_quarantine": True, "write": True, "dry_run": True}],
)
def test_write_is_refused_outside_a_quarantine_replay(
    request_fields: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError):
        ModelProjectionDlqRedriveRequest(**request_fields)


def test_each_declared_writer_subscribes_to_its_topic() -> None:
    contract = yaml.safe_load(
        (NODES / "node_projection_dlq_redrive_effect" / "contract.yaml").read_text()
    )
    config = contract["config"]["projection_dlq_redrive"]
    assert config["quarantine_topic"] == "onex.dlq.omnibase-infra.quarantine.v1"
    writers = config["quarantine_writers"]
    assert {t: w["node"] for t, w in writers.items()} == {
        DOD_TOPIC: DOD,
        USAGE_TOPIC: USAGE,
        "onex.evt.omnibase-infra.delegation-completed.v1": DELEGATION,
        "onex.evt.omnibase-infra.delegation-failed.v1": DELEGATION,
    }
    for topic, spec in writers.items():
        writer = yaml.safe_load((NODES / spec["node"] / "contract.yaml").read_text())
        assert topic in writer["event_bus"]["subscribe_topics"]


class _Record:
    def __init__(self, offset: int, value: bytes | None) -> None:
        self.offset = offset
        self.value = value


class _Consumer:
    """One partition of two records; ``stalls`` answers empty after the first."""

    def __init__(self, *, stalls: bool = False) -> None:
        self.records = [_Record(0, b"a"), _Record(1, None)]
        self.stalls = stalls
        self.at = 0
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True

    async def topics(self) -> set[str]:
        return {"q"}

    def assign(self, partitions: list[TopicPartition]) -> None:
        """The double needs no assignment."""

    def partitions_for_topic(self, topic: str) -> set[int]:
        return {0}

    async def end_offsets(self, tps: list[TopicPartition]) -> dict[Any, int]:
        return dict.fromkeys(tps, 2)

    async def seek_to_beginning(self, *tps: TopicPartition) -> None:
        """The double always reads from the start."""

    async def position(self, tp: TopicPartition) -> int:
        return self.at

    async def getmany(self, **_: Any) -> dict[Any, list[_Record]]:
        if self.at >= (1 if self.stalls else 2):
            return {}
        record = self.records[self.at]
        self.at += 1
        return {TopicPartition("q", 0): [record]}


@pytest.mark.parametrize("stalls", [False, True])
async def test_the_reader_yields_every_record_or_says_it_stopped(
    monkeypatch: pytest.MonkeyPatch, stalls: bool
) -> None:
    consumer = _Consumer(stalls=stalls)

    async def start(bootstrap: str) -> _Consumer:
        return consumer

    monkeypatch.setattr(_kafka_readers, "_consumer", start)
    monkeypatch.setattr(_kafka_readers, "apply_topic_namespace", lambda t: t)
    monkeypatch.setenv(_kafka_readers.BOOTSTRAP_ENV, "broker.invalid:9092")
    read: list[tuple[int, int, bytes]] = []

    async def drain() -> None:
        async for record in _kafka_readers.LazyKafkaDeadLetterReader().read_records(
            "q"
        ):
            read.append(record)

    if stalls:
        with pytest.raises(QuarantineScanIncompleteError):
            await drain()
        assert read == [(0, 0, b"a")]
    else:
        await drain()
        assert read == [(0, 0, b"a"), (0, 1, b"")]
    assert consumer.stopped
