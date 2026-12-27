# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's strict read of the stored live write approval (OMN-28562).

The expected answers are written by hand from the ticket's criteria. The broker is a stand-in that serves the calls a
consumer with no group makes, so every case runs the real read.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import asyncpg
import pytest
import yaml
from aiokafka.structs import ConsumerRecord, TopicPartition
from omnibase_infra.topics.topic_namespace import apply_topic_namespace
from temporalio.client import WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Worker

from omnimarket.handlers.overlay_store import customer_path_settings, declared_source
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.models.overlay_store import (
    ModelOverlaySettingAudit,
    ModelOverlayStoreWrite,
    document_digest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers import (
    sprint_closer_sources as sources_module,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LiveWriteRefusedError,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    StrictApprovalReader,
)
from omnimarket.testing.publisher_contract_fixture import publisher_event_type
from tests.nodes.node_sprint_closer_effect import closer_seam
from tests.test_overlay_store_real_postgres import MIGRATION_FILES, MIGRATIONS, _dsn

pytestmark = pytest.mark.unit

# Taken at import, before the suite's own stand-in for a declared store replaces it.
REAL_RESOLVE = declared_source.resolve_declared_overlay_store

RECORD = "sprint_closer_live_approval"
TICKET = "OMN-123"
NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"
TOPIC = yaml.safe_load(
    (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text("utf-8")
)["snapshot_read"]["topic"]
DECISION_POINT = (
    "permission is decided at the partition ends taken when the last approval read "
    "before a write starts, and a withdrawal after that point may still allow that "
    "one write"
)

CLAIM_POINT = "before the claim a withdrawal always wins, after it only as best effort"

Held = tuple[bytes | None, bytes]


def record(
    tickets: list[str], revision: object, *, loaded_at: str = "2026-01-01T00:00:00Z"
) -> Held:
    document = {"approved_ticket_ids": tickets}
    value: dict[str, object] = {
        "overlay_id": RECORD,
        "digest": document_digest(document),
        "document": document,
        "source_ref": "operator-set",
        "loaded_by": "test",
        "loaded_at": loaded_at,
    }
    if revision is not None:
        value["revision"] = revision
    return RECORD.encode(), json.dumps(value).encode()


def grant(revision: object, **more: Any) -> Held:
    return record([TICKET], revision, **more)


def withdrawal(revision: object, **more: Any) -> Held:
    return record([], revision, **more)


class Topic:
    """A partitioned topic on a broker, and how often a read of it was opened."""

    def __init__(self, *partitions: list[Held]) -> None:
        self.partitions: list[list[Held]] = list(partitions) or [[]]
        self.first_offset = 0
        self.visible = True
        self.partition_data = True
        self.stops_after: int | None = None
        self.retention_moves = False
        self.arrives_during_read: list[Held] = []
        self.opened = 0

    def consumer(self) -> Consumer:
        self.opened += 1
        return Consumer(self)


class Consumer:
    def __init__(self, topic: Topic) -> None:
        self.topic = topic
        self.at: dict[TopicPartition, int] = {}
        self.begin_calls = 0

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def topics(self) -> set[str]:
        return {apply_topic_namespace(TOPIC)} if self.topic.visible else set()

    def partitions_for_topic(self, topic: str) -> set[int] | None:
        if not self.topic.partition_data:
            return None
        return set(range(len(self.topic.partitions)))

    def assign(self, partitions: list[TopicPartition]) -> None:
        return None

    def seek(self, partition: TopicPartition, offset: int) -> None:
        self.at[partition] = offset

    async def position(self, partition: TopicPartition) -> int:
        return self.at[partition]

    async def beginning_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        self.begin_calls += 1
        moved = 1 if self.topic.retention_moves and self.begin_calls > 1 else 0
        return dict.fromkeys(partitions, self.topic.first_offset + moved)

    async def end_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        return {
            p: self.topic.first_offset + len(self.topic.partitions[p.partition])
            for p in partitions
        }

    async def getmany(
        self, *partitions: TopicPartition, timeout_ms: int, max_records: int | None
    ) -> dict[TopicPartition, list[ConsumerRecord[bytes, bytes]]]:
        for late in self.topic.arrives_during_read:
            self.topic.partitions[0].append(late)
        self.topic.arrives_during_read = []
        found: dict[TopicPartition, list[ConsumerRecord[bytes, bytes]]] = {}
        for partition in partitions:
            held = self.topic.partitions[partition.partition]
            index = self.at[partition] - self.topic.first_offset
            last = len(held)
            if self.topic.stops_after is not None:
                last = min(last, self.topic.stops_after)
            if index >= last:
                continue
            key, value = held[index]
            found[partition] = [
                ConsumerRecord(
                    topic=partition.topic,
                    partition=partition.partition,
                    offset=self.at[partition],
                    timestamp=0,
                    timestamp_type=0,
                    key=key,
                    value=value,
                    checksum=None,
                    serialized_key_size=0,
                    serialized_value_size=0,
                    headers=(),
                )
            ]
            self.at[partition] += 1
        return found


class Lane:
    """The lane's store: which lane was asked, and the topic it holds."""

    def __init__(self, topic: Topic) -> None:
        self.topic = topic
        self.asked: list[str | None] = []


def use_lane(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    topic: Topic,
    *,
    bus_lane: str | None = "testlane",
) -> Lane:
    from omnimarket.handlers.overlay_store import lane_log_strict_read as strict

    lane = Lane(topic)
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", REAL_RESOLVE)

    @contextlib.asynccontextmanager
    async def consumers(overlay: Any) -> AsyncIterator[Any]:
        lane.asked.append(overlay.bus_lane)
        yield topic.consumer

    monkeypatch.setattr(strict, "open_lane_consumers", consumers)
    loader = tmp_path / "roots" / "node_overlay_store_load_effect"
    loader.mkdir(parents=True, exist_ok=True)
    declared: dict[str, object] = {"bus": "kafka", "loaded_by": "test"}
    if bus_lane:
        declared["bus_lane"] = bus_lane
    else:
        declared["kafka_bootstrap"] = "127.0.0.1:1"
    (loader / "overlay.yaml").write_text(yaml.safe_dump(declared), "utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    return lane


def read() -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_strict_approval_read import (
        HandlerStrictApprovalRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelStrictApprovalReadRequest,
    )

    return HandlerStrictApprovalRead().handle(ModelStrictApprovalReadRequest())


def assert_granted(reading: Any) -> None:
    assert reading.unread_reason is None
    assert reading.approved_ticket_ids == (TICKET,)


def assert_withdrawn(reading: Any) -> None:
    assert reading.unread_reason is None
    assert reading.approved_ticket_ids == ()


def assert_unread(reading: Any, why: str) -> None:
    assert reading.approved_ticket_ids is None
    assert reading.unread_reason is not None
    assert why in reading.unread_reason


# --- AC1 --------------------------------------------------------------------


def test_complete_read_or_unread_reads_every_partition_from_the_first_kept_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    other = (b"another_setting", b"{}")
    topic = Topic([other, other], [grant(7), other, other], [other])
    topic.first_offset = 5
    use_lane(monkeypatch, tmp_path, topic)
    reading = read()
    assert_granted(reading)
    assert reading.revision == 7


def test_complete_read_or_unread_with_no_record_of_the_key_is_no_approval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([], []))
    reading = read()
    assert reading.unread_reason is None
    assert reading.approved_ticket_ids is None


def test_complete_read_or_unread_stops_at_the_ends_taken_at_the_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(7)])
    topic.arrives_during_read = [withdrawal(8)]
    use_lane(monkeypatch, tmp_path, topic)
    assert_granted(read())


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"visible": False}, "may not see it"),
        ({"partition_data": False}, "no partition data"),
        ({"stops_after": 1}, "end was not reached"),
        ({"retention_moves": True}, "moved during the read"),
    ],
    ids=["topic-not-visible", "empty-partition-data", "end-not-reached", "moved"],
)
def test_complete_read_or_unread_names_why(
    change: dict[str, object],
    why: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    topic = Topic([grant(7), withdrawal(8)])
    for name, value in change.items():
        setattr(topic, name, value)
    use_lane(monkeypatch, tmp_path, topic)
    assert_unread(read(), why)


def test_complete_read_or_unread_keeps_nothing_from_a_kept_grant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    assert_granted(read())
    topic.visible = False
    assert_unread(read(), "may not see it")


# --- AC2 --------------------------------------------------------------------


@pytest.mark.parametrize(
    "held",
    [
        [grant(7), withdrawal(8), grant(7, loaded_at="2026-02-01T00:00:00Z")],
        [withdrawal(8, loaded_at="2025-01-01T00:00:00Z"), grant(7)],
        [grant(7), withdrawal(8)],
        [withdrawal(8)],
        [withdrawal(8), withdrawal(8, loaded_at="2026-02-01T00:00:00Z")],
    ],
    ids=["late-old-grant", "old-load-time", "in-order", "plain", "said-twice"],
)
def test_highest_revision_decides_withdrawn(
    held: list[Held], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic(held))
    assert_withdrawn(read())


def test_highest_revision_decides_across_partitions_and_a_plain_grant_stands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([grant(9)], [withdrawal(8)]))
    assert_granted(read())


@pytest.mark.parametrize(
    ("held", "why"),
    [
        ([grant(8), withdrawal(8)], "two documents"),
        ([grant(8), withdrawal(8), grant(9)], "two documents"),
        ([grant("8")], "whole number"),
        ([grant(8.0)], "whole number"),
        ([grant(True)], "whole number"),
        ([grant(None)], "whole number"),
        ([grant(0)], "whole number"),
        ([grant(7), (RECORD.encode(), b"not json"), grant(9)], "malformed"),
        ([grant(7), (RECORD.encode(), b"")], "malformed"),
        ([grant(7), (RECORD.encode(), b'{"revision": 8}')], "malformed"),
        ([grant(7), (None, b"{}")], "key"),
        ([grant(7), (b"\xff\xfe", b"{}")], "key"),
    ],
    ids=[
        "two-documents",
        "two-documents-below-the-highest",
        "text",
        "fraction",
        "boolean",
        "no-revision",
        "not-yet-stored",
        "malformed-between",
        "empty-value",
        "wrong-shape",
        "no-key",
        "undecodable-key",
    ],
)
def test_highest_revision_decides_or_the_record_is_unread(
    held: list[Held], why: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic(held))
    assert_unread(read(), why)


def test_highest_revision_decides_and_another_settings_bad_record_is_passed_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([(b"another", b"not json"), grant(7)]))
    assert_granted(read())


def notice(event_type: str = TOPIC, **payload: object) -> Held:
    """The keyless terminal event the projection publishes on the settings topic after each record."""
    envelope = {
        "event_type": event_type,
        "source_tool": "projection-reducer",
        "payload": payload or {"projected": True},
    }
    return None, json.dumps(envelope).encode()


def test_highest_revision_decides_past_the_projections_keyless_notices(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    held = [notice(), grant(7), notice(), withdrawal(8), notice()]
    use_lane(monkeypatch, tmp_path, Topic(held))
    assert_withdrawn(read())


@pytest.mark.parametrize(
    "keyless",
    [
        notice(projected=True, document={}),
        notice(overlay_id=RECORD),
        notice("onex.evt.omnimarket.another.v1"),
    ],
    ids=["payload-holds-more", "payload-names-a-setting", "another-event"],
)
def test_highest_revision_decides_and_no_other_keyless_record_is_passed_over(
    keyless: Held, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([grant(7), keyless]))
    assert_unread(read(), "key")


# --- AC3 --------------------------------------------------------------------


def write(call: BusTicketCall, operation: str = "comment") -> None:
    call(
        {
            "operation": operation,
            "ticket_id": TICKET,
            "body": "b",
            "idempotency_key": "k",
        }
    )


class Sent:
    def __init__(self) -> None:
        self.requests: list[str] = []

    def __call__(self, request: Any) -> Any:
        from omnimarket.models.scm import ModelScmTerminal

        self.requests.append(request.operation.value)
        return ModelScmTerminal.model_construct(
            failed=False, payload={"outcome": "completed", "result": {}}
        )


def test_read_anew_in_a_warm_worker_before_every_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    sent = Sent()
    call = BusTicketCall(call=sent)
    write(call)
    write(call)
    assert topic.opened == 2
    topic.partitions[0].append(withdrawal(8))
    with pytest.raises(LiveWriteRefusedError):
        write(call)
    assert topic.opened == 3
    assert sent.requests == ["comment", "comment"]


def test_read_anew_in_a_warm_worker_and_a_lower_revision_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    topic = Topic([grant(9)])
    use_lane(monkeypatch, tmp_path, topic)
    sent = Sent()
    call = BusTicketCall(call=sent)
    write(call)
    topic.partitions = [[grant(8)]]
    with pytest.raises(LiveWriteRefusedError) as refused:
        write(call)
    assert refused.value.decision.refusal == "approval_unread"
    assert "lower than" in refused.value.decision.detail
    assert sent.requests == ["comment"]


def test_read_anew_in_a_warm_worker_before_the_resend_after_no_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
        TicketBusCallError,
    )

    topic = Topic([grant(7)])
    use_lane(monkeypatch, tmp_path, topic)
    sent: list[str] = []

    def silent(request: Any) -> Any:
        sent.append(request.operation.value)
        topic.partitions[0].append(withdrawal(8))
        raise TicketBusCallError("no terminal") from TimeoutError()

    with pytest.raises(RuntimeError, match="unknown outcome"):
        BusTicketCall(call=silent)(
            {
                "operation": "transition",
                "ticket_id": TICKET,
                "state": "Done",
                "idempotency_key": "k",
            }
        )
    assert sent == ["transition"]
    assert topic.opened == 2


# --- AC4 --------------------------------------------------------------------


class Declared:
    def __init__(self, held: dict[str, object] | None, answers: bool = True) -> None:
        self.held = held
        self.answers = answers

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if not self.answers:
            raise ConnectionError("no answer")
        return self.held


def declare(monkeypatch: pytest.MonkeyPatch, store: Declared) -> None:
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_a, **_k: store
    )


@pytest.mark.parametrize(
    "store",
    [
        Declared(None, answers=False),
        Declared({"revision": 3}),
        Declared({"document": {"approved_ticket_ids": [TICKET]}}),
    ],
    ids=["silent", "no-document", "no-revision"],
)
def test_order_of_sources_a_failed_declared_store_never_reaches_the_lane(
    store: Declared, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    declare(monkeypatch, store)
    reading = read()
    assert reading.approved_ticket_ids is None
    assert reading.unread_reason is not None
    assert lane.asked == []


def test_order_of_sources_a_declared_store_that_cannot_be_built_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    monkeypatch.setenv("ONEX_SETTINGS_STORE_KIND", "no-such-kind")
    assert_unread(read(), "declared settings store")
    assert lane.asked == []


def test_order_of_sources_a_declared_store_answers_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    declare(
        monkeypatch,
        Declared({"document": {"approved_ticket_ids": []}, "revision": 3}),
    )
    assert_withdrawn(read())
    assert lane.asked == []


def test_order_of_sources_a_declared_store_with_no_record_never_asks_the_lane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    declare(monkeypatch, Declared(None))
    reading = read()
    assert reading.approved_ticket_ids is None
    assert reading.unread_reason is None
    assert lane.asked == []


def test_order_of_sources_the_lane_is_asked_by_name_when_none_is_declared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    reading = read()
    assert_granted(reading)
    assert lane.asked == ["testlane"]
    assert "testlane" in reading.source


def test_order_of_sources_a_loader_that_names_no_lane_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]), bus_lane=None)
    assert_unread(read(), "names no lane")
    assert lane.asked == []


def test_order_of_sources_searches_no_host_copy_and_no_clone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS")

    def refused(*_a: object, **_k: object) -> None:
        raise AssertionError("a host store root or a clone was searched")

    monkeypatch.setattr(
        "omnimarket.handlers.node_overlay_reader.find_node_overlay", refused
    )
    assert_unread(read(), "no settings store is declared")
    assert lane.asked == []


# --- AC5 --------------------------------------------------------------------


def test_decision_point_is_stated_in_the_contract() -> None:
    contract = yaml.safe_load(
        (NODES / "node_sprint_closer_effect" / "contract.yaml").read_text("utf-8")
    )
    text = contract["env_dependencies"]["ONEX_SETTINGS_STORE_KIND"]["description"]
    assert DECISION_POINT in " ".join(text.split())
    assert CLAIM_POINT in " ".join(text.split())


def test_decision_point_is_stated_before_an_approval(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.runtime_sprint_closer import main

    with pytest.raises(SystemExit):
        main(["run-once", "--help"])
    shown = " ".join(capsys.readouterr().out.split())
    assert DECISION_POINT in shown
    assert CLAIM_POINT in shown

    use_lane(monkeypatch, tmp_path, Topic([]))
    with pytest.raises(LiveWriteRefusedError) as refused:
        write(BusTicketCall(call=Sent()))
    assert DECISION_POINT in refused.value.decision.detail


# --- AC8 --------------------------------------------------------------------


def envelope(**changed: object) -> dict[str, object]:
    """The projection's terminal notice as the runtime writes it, with members changed."""
    base: dict[str, object] = {
        "payload": {"projected": True},
        "envelope_id": str(uuid4()),
        "envelope_timestamp": "2026-01-01T00:00:00Z",
        "correlation_id": str(uuid4()),
        "source_tool": "projection-reducer",
        "event_type": TOPIC,
    }
    return {**base, **changed}


def keyless(body: str) -> Held:
    return None, body.encode()


def test_only_the_genuine_notice_is_passed_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    genuine = keyless(json.dumps(envelope()))
    use_lane(monkeypatch, tmp_path, Topic([grant(7), genuine]))
    assert_granted(read())


@pytest.mark.parametrize(
    "body",
    [
        json.dumps(envelope(payload={"projected": False})),
        json.dumps(envelope(payload={"projected": 1})),
        json.dumps(envelope(payload={"projected": "true"})),
        json.dumps(envelope(payload={"projected": None})),
        json.dumps(envelope(payload={"projected": True, "document": {}})),
        json.dumps(envelope(source_tool="auto-wiring")),
        json.dumps(envelope(source_tool=None)),
        json.dumps(
            envelope(
                event_type=publisher_event_type(
                    "onex.evt.omnimarket.overlay-setting-set.v1"
                )
            )
        ),
        json.dumps(envelope(overlay_id=RECORD)),
        json.dumps(envelope(revision=9)),
        json.dumps(envelope(correlation_id="not-an-id")),
        json.dumps(envelope())[:-1] + ', "source_tool": "projection-reducer"}',
        json.dumps(envelope()).replace(
            '"projected": true', '"projected": false, "projected": true'
        ),
    ],
    ids=[
        "false",
        "one",
        "text",
        "null",
        "payload-holds-more",
        "another-source",
        "no-source",
        "another-event",
        "a-setting-field",
        "a-revision",
        "no-envelope",
        "member-twice",
        "projected-twice",
    ],
)
def test_only_the_genuine_notice_and_no_other_keyless_record(
    body: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_lane(monkeypatch, tmp_path, Topic([grant(7), keyless(body)]))
    assert_unread(read(), "key")


# --- AC7 --------------------------------------------------------------------

LATER = datetime(2099, 1, 1, tzinfo=UTC)


class PerCallPostgres:
    """The real Postgres store, one pool per call, so it serves a caller on any event loop."""

    def __init__(self, database: str) -> None:
        self.database = database

    async def _call(self, name: str, argument: object) -> Any:
        pool = await asyncpg.create_pool(_dsn(self.database), min_size=1, max_size=2)
        try:
            return await getattr(PostgresOverlayStore(pool), name)(argument)
        finally:
            await pool.close()

    async def read_current(self, overlay_id: str) -> Any:
        return await self._call("read_current", overlay_id)

    async def apply_write(self, write: Any) -> Any:
        return await self._call("apply_write", write)


async def _database(statement: str) -> None:
    admin = await asyncpg.connect(_dsn())
    try:
        await admin.execute(statement)
    finally:
        await admin.close()


async def _migrate(database: str) -> None:
    connection = await asyncpg.connect(_dsn(database))
    try:
        await connection.execute("CREATE SCHEMA IF NOT EXISTS omninode_internal")
        for name in MIGRATION_FILES:
            await connection.execute((MIGRATIONS / name).read_text("utf-8"))
    finally:
        await connection.close()


@pytest.fixture
def store() -> Iterator[Any]:
    """A real Postgres where its password is set, else the in-memory store with the same revision rules. No skip."""
    if not os.environ.get("INTEGRATION_POSTGRES_PASSWORD"):
        yield InMemoryOverlayStore()
        return
    database = f"claim_{uuid4().hex[:12]}"
    asyncio.run(_database(f"CREATE DATABASE {database}"))
    asyncio.run(_migrate(database))
    try:
        yield PerCallPostgres(database)
    finally:
        asyncio.run(_database(f"DROP DATABASE {database} WITH (FORCE)"))


async def put(store: Any, tickets: list[str], entries: dict[str, Any]) -> int:
    """An operator's set of the whole record, on the revision the store holds."""
    held = await store.read_current(RECORD)
    based_on = 0 if held is None else int(held["revision"])
    document = {"approved_ticket_ids": tickets, "entries": entries}
    write_id = str(uuid4())
    now = datetime.now(UTC)
    await store.apply_write(
        ModelOverlayStoreWrite(
            overlay_id=RECORD,
            digest=document_digest(document),
            document=document,
            source_ref="operator-set",
            loaded_by="test",
            loaded_at=now,
            operator_paths=("entries",),
            write_id=write_id,
            based_on_revision=based_on,
            audit=ModelOverlaySettingAudit(
                overlay_id=RECORD,
                key="approved_ticket_ids",
                setting_path="approved_ticket_ids",
                actor="test",
                previous_present=False,
                previous_value=None,
                new_value=tickets,
                document_digest=document_digest(document),
                set_at=now,
            ),
        )
    )
    return based_on + 1


def approved(until: datetime = LATER) -> dict[str, Any]:
    return {TICKET: {"state": "approved", "valid_until": until.isoformat()}}


def stored(store: Any) -> dict[str, Any]:
    held = asyncio.run(store.read_current(RECORD))
    return {
        "revision": held["revision"],
        "tickets": held["document"]["approved_ticket_ids"],
        "state": held["document"]["entries"].get(TICKET, {}).get("state"),
    }


def grant_at_seven(store: Any) -> None:
    for number in range(6):
        asyncio.run(put(store, [f"OMN-{900 + number}"], {}))
    assert asyncio.run(put(store, [TICKET], approved())) == 7


def claim(store: Any, **more: Any) -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        claim_close,
    )

    values: dict[str, Any] = {
        "ticket_id": TICKET,
        "run_id": "run-a",
        "write_id": str(uuid4()),
        "now": datetime.now(UTC),
        **more,
    }
    return asyncio.run(claim_close(store, **values))


def refused_claim(store: Any, **more: Any) -> str:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        CloseClaimRefusedError,
    )

    with pytest.raises(CloseClaimRefusedError) as refusal:
        claim(store, **more)
    return str(refusal.value)


def mark_used(store: Any, taken: Any) -> bool:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        mark_claim_used,
    )

    return asyncio.run(
        mark_claim_used(store, taken, write_id=str(uuid4()), now=datetime.now(UTC))
    )


class Between:
    """A store where ``then`` happens after a caller read it and before the caller writes."""

    def __init__(self, store: Any, then: Any) -> None:
        self.store = store
        self.then = then

    async def read_current(self, overlay_id: str) -> Any:
        held = await self.store.read_current(overlay_id)
        then, self.then = self.then, None
        if then is not None:
            await then()
        return held

    async def apply_write(self, write: Any) -> Any:
        return await self.store.apply_write(write)


def test_one_claim_one_request_takes_the_grant_on_its_revision(store: Any) -> None:
    grant_at_seven(store)
    taken = claim(store)
    assert taken.grant_revision == 7
    assert taken.valid_until == LATER
    assert stored(store) == {"revision": 8, "tickets": [TICKET], "state": "claimed"}


def test_one_claim_one_request_loses_to_a_withdrawal_stored_first(store: Any) -> None:
    grant_at_seven(store)
    behind = Between(store, lambda: put(store, [], approved()))
    assert "not committed fresh" in refused_claim(behind)
    assert stored(store) == {"revision": 8, "tickets": [], "state": "approved"}


def test_one_claim_one_request_refuses_a_replayed_commit(store: Any) -> None:
    grant_at_seven(store)
    grant_record = asyncio.run(store.read_current(RECORD))
    write_id = str(uuid4())
    taken = claim(store, write_id=write_id)
    asyncio.run(put(store, [], {}))

    class Stale:
        async def read_current(self, overlay_id: str) -> Any:
            return grant_record

        async def apply_write(self, write: Any) -> Any:
            return await store.apply_write(write)

    # The same write again after the withdrawal: committed, at revision 8 on 7, but replayed.
    assert "replayed=True" in refused_claim(Stale(), write_id=taken.write_id)
    assert stored(store)["revision"] == 9
    assert stored(store)["tickets"] == []


def test_one_claim_one_request_refuses_another_revision(store: Any) -> None:
    grant_at_seven(store)

    class Skips(Between):
        async def apply_write(self, write: Any) -> Any:
            reply = await self.store.apply_write(write)
            return reply.model_copy(update={"revision": 10})

    assert "revision 10 on 7" in refused_claim(Skips(store, None))


def test_one_claim_one_request_takes_a_lost_answer_as_no_claim(store: Any) -> None:
    grant_at_seven(store)

    class Lost(Between):
        async def apply_write(self, write: Any) -> Any:
            await self.store.apply_write(write)
            raise ConnectionError("no answer")

    assert "outcome unknown" in refused_claim(Lost(store, None))
    assert "claimed" in refused_claim(store)
    assert stored(store)["revision"] == 8


def test_one_claim_one_request_goes_to_one_of_two_starters(store: Any) -> None:
    grant_at_seven(store)
    second: list[Any] = []

    async def other_starter() -> None:
        from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
            claim_close,
        )

        second.append(
            await claim_close(
                store,
                ticket_id=TICKET,
                run_id="run-b",
                write_id=str(uuid4()),
                now=datetime.now(UTC),
            )
        )

    assert "not committed fresh" in refused_claim(Between(store, other_starter))
    assert [taken.run_id for taken in second] == ["run-b"]


def test_one_claim_one_request_refuses_an_expired_grant(store: Any) -> None:
    grant_at_seven(store)
    assert "expired" in refused_claim(store, now=datetime(2100, 1, 1, tzinfo=UTC))


def transition(call: BusTicketCall, ticket: str = TICKET) -> str:
    """The refusal of one state change, or an empty text when it was sent."""
    try:
        call(
            {
                "operation": "transition",
                "ticket_id": ticket,
                "state": "Done",
                "idempotency_key": "k",
            }
        )
    except LiveWriteRefusedError as exc:
        return str(exc.decision.refusal)
    return ""


class Recording:
    """The stand-in of the ticket system behind the port: counts what left, and may never answer or die."""

    def __init__(
        self,
        then: BaseException | None = None,
        *,
        state: str = "In Review",
        fails: bool = False,
        moves: bool = True,
    ) -> None:
        self.sent: list[str] = []
        self.then = then
        self.state = state
        self.fails = fails
        self.moves = moves

    def __call__(self, request: Any) -> Any:
        from omnimarket.models.scm import ModelScmTerminal

        if request.operation.value == "read":
            return ModelScmTerminal.model_construct(
                failed=False,
                payload={
                    "outcome": "completed",
                    "result": {"ticket_status": self.state},
                },
            )
        self.sent.append(request.operation.value)
        if self.then is not None:
            raise self.then
        if self.fails:
            return ModelScmTerminal.model_construct(
                failed=True, payload={"outcome": "failed"}
            )
        if self.moves:
            self.state = "Done"
        return ModelScmTerminal.model_construct(
            failed=False, payload={"outcome": "completed", "result": {}}
        )


def lost_answer() -> BaseException:
    from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
        TicketBusCallError,
    )

    error = TicketBusCallError("no terminal")
    error.__cause__ = TimeoutError()
    return error


def verdict_counts(failed: int = 0) -> Any:
    from omnimarket.models.closer_guard_facts import ModelCloserVerdictCounts

    return ModelCloserVerdictCounts(
        total_checks=2,
        verified_count=2 - failed,
        failed_count=failed,
        non_probative_count=0,
        behavior_proving_count=2,
    )


def ready_for(taken: Any, state_dir: Path, **more: Any) -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelCloseReady,
    )

    values: dict[str, Any] = {
        "ticket_id": taken.ticket_id,
        "ticket_state": "In Review",
        "verdict": verdict_counts(),
        "verdict_home": sources_module.verdict_home_id(state_dir),
        **more,
    }
    return ModelCloseReady(**values)


async def dispatch_async(
    store: Any,
    port: Any,
    taken: Any,
    state_dir: Path,
    *,
    ready: Any = None,
    clock: Any = None,
) -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        dispatch_claimed_close,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    return await dispatch_claimed_close(
        store,
        port,
        taken,
        ready or ready_for(taken, state_dir),
        verdicts=DoneVerdictStore(state_dir),
        verdict_home=sources_module.verdict_home_id(state_dir),
        clock=clock or (lambda: datetime.now(UTC)),
        lane="test",
    )


def dispatch(*args: Any, **more: Any) -> Any:
    return asyncio.run(dispatch_async(*args, **more))


def recorded_verdict(state_dir: Path) -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    return DoneVerdictStore(state_dir).read(TICKET)


def test_one_claim_one_request_sends_once_and_settles_used(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    report = dispatch(store, port, taken, tmp_path)
    assert (report.requested, report.acknowledged, report.changed_by_run) == (
        True,
        True,
        True,
    )
    assert stored(store)["state"] == "used"
    assert recorded_verdict(tmp_path) == verdict_counts()
    # A second starter, a restart and another workflow server hold the same claim.
    port.state = "In Review"
    again = dispatch(store, port, taken, tmp_path)
    assert (again.requested, again.detail) == (False, "the held entry is used")
    assert port.sent == ["transition"]


def test_one_claim_one_request_goes_to_one_of_two_calls_at_once(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording(moves=False)

    async def both() -> list[Any]:
        read = asyncio.Barrier(2)

        class Together(Between):
            async def read_current(self, overlay_id: str) -> Any:
                held = await self.store.read_current(overlay_id)
                if self.then is None:
                    self.then = "read"
                    await read.wait()
                return held

        return await asyncio.gather(
            dispatch_async(Together(store, None), port, taken, tmp_path),
            dispatch_async(Together(store, None), port, taken, tmp_path),
        )

    reports = asyncio.run(both())
    assert sorted(r.requested for r in reports) == [False, True]
    assert port.sent == ["transition"]


@pytest.mark.parametrize("lost", ["worker-killed", "lost-answer", "failed-terminal"])
def test_one_claim_one_request_is_never_sent_again(
    lost: str, store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording(
        KeyboardInterrupt()
        if lost == "worker-killed"
        else lost_answer()
        if lost == "lost-answer"
        else None,
        fails=lost == "failed-terminal",
    )
    if lost == "worker-killed":
        with pytest.raises(KeyboardInterrupt):
            dispatch(store, port, taken, tmp_path)
    else:
        report = dispatch(store, port, taken, tmp_path)
        assert (report.requested, report.unknown_outcome) == (True, True)
    assert stored(store)["state"] == "sending"
    port.then, port.fails = None, False
    assert dispatch(store, port, taken, tmp_path).requested is False
    assert mark_used(store, taken) is False
    assert "sending" in refused_claim(store)
    assert stored(store)["state"] == "sending"
    assert port.sent == ["transition"]


@pytest.mark.parametrize(
    ("fails", "answer", "moves", "kept"),
    [
        (True, None, True, False),
        (False, "lost", True, True),
        (False, None, False, True),
    ],
    ids=["failed-terminal-not-done", "no-terminal", "completed-read-not-done-yet"],
)
def test_one_claim_one_request_keeps_the_verdict_while_the_write_may_happen(
    fails: bool,
    answer: str | None,
    moves: bool,
    kept: bool,
    store: Any,
    tmp_path: Path,
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording(lost_answer() if answer else None, fails=fails, moves=moves)
    dispatch(store, port, taken, tmp_path)
    assert (recorded_verdict(tmp_path) is not None) is kept


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"run_id": "run-b"}, "the held claim is another one"),
        ({"write_id": "another"}, "the held claim is another one"),
        ({"grant_revision": 6}, "the held claim is another one"),
        ({"ticket_id": "OMN-456"}, "the approval was withdrawn"),
    ],
    ids=["run", "write-id", "revision", "ticket"],
)
def test_one_claim_one_request_serves_its_own_claim_alone(
    changed: dict[str, Any], why: str, store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store).model_copy(update=changed)
    port = Recording()
    report = dispatch(store, port, taken, tmp_path)
    assert report.detail == why
    assert port.sent == []


def test_one_claim_one_request_stops_at_expiry_use_and_withdrawal(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    late = dispatch(store, port, taken, tmp_path, clock=lambda: taken.valid_until)
    assert late.detail == "the claim has expired"
    assert mark_used(store, taken) is True
    assert dispatch(store, port, taken, tmp_path).detail == "the held entry is used"
    asyncio.run(put(store, [], {}))
    assert dispatch(store, port, taken, tmp_path).requested is False
    assert port.sent == []


def test_one_claim_one_request_checks_the_time_again_at_the_commit(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    before = datetime.now(UTC)
    ticks = iter([before, before])
    report = dispatch(
        store, port, taken, tmp_path, clock=lambda: next(ticks, taken.valid_until)
    )
    assert "expired at its commit" in report.detail
    assert stored(store)["state"] == "sending"
    assert port.sent == []


def test_one_claim_one_request_commits_over_no_withdrawal(
    store: Any, tmp_path: Path
) -> None:
    """A withdrawal stored after the dispatch read the grant and before its commit sends nothing."""
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    behind = Between(store, lambda: put(store, [], {}))
    assert dispatch(behind, port, taken, tmp_path).requested is False
    assert stored(store)["tickets"] == []
    assert port.sent == []
    assert recorded_verdict(tmp_path) is None


@pytest.mark.parametrize("answer", ["replayed", "lost", "another-revision"])
def test_one_claim_one_request_sends_on_a_fresh_commit_only(
    answer: str, store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()

    class Answers(Between):
        async def apply_write(self, write: Any) -> Any:
            reply = await self.store.apply_write(write)
            if answer == "lost":
                raise ConnectionError("no answer")
            if answer == "replayed":
                return reply.model_copy(update={"replayed": True})
            return reply.model_copy(update={"revision": 42})

    report = dispatch(Answers(store, None), port, taken, tmp_path)
    assert report.requested is False
    assert stored(store)["state"] == "sending"
    assert dispatch(store, port, taken, tmp_path).requested is False
    assert port.sent == []


@pytest.mark.parametrize(
    ("state", "why"),
    [("Done", "the ticket reads Done already"), ("Todo", "the ticket moved to Todo")],
)
def test_one_claim_one_request_sends_nothing_for_a_ticket_moved_meanwhile(
    state: str, why: str, store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording(state=state)
    assert dispatch(store, port, taken, tmp_path).detail.startswith(why)
    assert stored(store)["state"] == "claimed"
    assert port.sent == []


def test_one_claim_one_request_refuses_a_ready_answer_of_another_host(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    elsewhere = ready_for(taken, tmp_path / "worker")
    report = dispatch(store, port, taken, tmp_path / "starter", ready=elsewhere)
    assert "another state directory" in report.detail
    assert port.sent == []


def test_one_claim_one_request_marks_used_only_its_own_held_claim(store: Any) -> None:
    grant_at_seven(store)
    taken = claim(store)
    assert mark_used(store, taken.model_copy(update={"write_id": "x"})) is False
    racing = Between(store, lambda: put(store, [], {}))
    assert mark_used(racing, taken) is False
    assert stored(store)["tickets"] == []
    assert stored(store)["revision"] == 9


def test_one_claim_one_request_has_no_port_without_the_dispatch(
    store: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The closer's own caller sends no write, whatever the stored claim says."""
    grant_at_seven(store)
    declare(monkeypatch, store)
    claim(store)
    recording = Recording()
    call = BusTicketCall(call=recording, claim_required=True)
    assert transition(call) == "claim_required"
    with pytest.raises(LiveWriteRefusedError):
        write(call)
    assert recording.sent == []
    built = sources_module.live_sources_from_env(tmp_path).linear.run
    assert isinstance(built, BusTicketCall)
    assert built.claim_required is True


def test_one_claim_one_request_refuses_a_bus_that_resends(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer

    monkeypatch.setattr(runtime_sprint_closer, "_claim_store", InMemoryOverlayStore)
    monkeypatch.setenv("KAFKA_MAX_RETRY_ATTEMPTS", "1")
    with pytest.raises(SystemExit):
        runtime_sprint_closer.main(["close-once", "--live", "--ticket", TICKET])
    assert "publish resends off" in capsys.readouterr().err


@pytest.mark.parametrize("answers", [True, False], ids=["ready", "lost-run"])
def test_one_claim_one_request_close_once_dispatches_a_ready_run(
    answers: bool, store: Any, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelSprintCloserPlan,
        ModelSprintCloserRunResult,
        ModelTicketOutcome,
    )

    grant_at_seven(store)
    port = Recording()

    class Client:
        async def execute_workflow(self, name: str, plan: str, **options: Any) -> Any:
            if not answers:
                raise RuntimeError("the run's answer was lost")
            taken = ModelSprintCloserPlan.model_validate_json(plan).claim
            outcome = ModelTicketOutcome(
                ticket_id=TICKET,
                verdict="close",
                action="set_done",
                dry_run=False,
                close_ready=ready_for(taken, tmp_path),
            )
            return ModelSprintCloserRunResult(
                workflow_id=options["id"], trigger="manual", outcomes=(outcome,)
            ).model_dump_json()

    report = asyncio.run(
        runtime_sprint_closer.close_once(
            Client(),
            store,
            "q",
            plan_for(None, dry_run=True),
            TICKET,
            port=port,
            state_dir=tmp_path,
        )
    )
    assert port.sent == (["transition"] if answers else [])
    assert stored(store)["state"] == "used"
    assert ("unknown_outcome" in report) is not answers


@pytest.mark.parametrize("verb", ["worker", "schedule", "seen-running", "run-once"])
def test_one_claim_one_request_has_one_live_entry_point(
    verb: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer

    with pytest.raises(SystemExit):
        runtime_sprint_closer.main([verb, "--live", "--change", "x#1"])
    assert "takes no --live" in capsys.readouterr().err


def plan_for(taken: Any, **more: Any) -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelSprintCloserPlan,
    )

    return ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=("Owner",),
        actor="test (none)",
        dry_run=False,
        ticket_ids=(TICKET,),
        claim=taken,
    ).model_copy(update=more)


class Ran:
    """Sources that record each ticket run; ``fails`` raises after recording."""

    batch_width = 1
    run_budget_seconds = 60

    def __init__(self, fails: bool = False) -> None:
        self.ran: list[str] = []
        self.fails = fails

    def list_ticket_ids(self, plan: Any) -> list[str]:
        return list(plan.ticket_ids)

    def run_ticket(self, plan: Any, ticket_id: str) -> Any:
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelTicketOutcome,
        )

        self.ran.append(ticket_id)
        if self.fails:
            raise RuntimeError("no_terminal; unknown outcome")
        return ModelTicketOutcome(
            ticket_id=ticket_id, verdict="leave", action="no_change", dry_run=False
        )


def activity_answer(
    plan: Any, workflow_id: str | None, attempt: int = 1
) -> tuple[list[str], str | None]:
    from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
        CloserRunVerdict,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        SprintCloserActivities,
    )

    ran = Ran()
    activities = SprintCloserActivities(ran, CloserRunVerdict())
    if workflow_id is None:
        raw = activities.run_ticket(plan.model_dump_json(), TICKET)
    else:
        environment = ActivityEnvironment()
        environment.info = dataclasses.replace(
            environment.info, workflow_id=workflow_id, attempt=attempt
        )
        raw = environment.run(activities.run_ticket, plan.model_dump_json(), TICKET)
    return ran.ran, json.loads(raw)["write_refusal"]


def test_one_claim_one_request_is_checked_by_the_activity_itself(store: Any) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        claim_workflow_id,
    )

    grant_at_seven(store)
    taken = claim(store)
    own = claim_workflow_id(taken)
    for part in (str(taken.grant_revision), taken.write_id, TICKET, taken.run_id):
        assert part in own
    other = claim_workflow_id(taken.model_copy(update={"write_id": "another"}))
    assert other != own
    assert activity_answer(plan_for(taken), own) == ([TICKET], None)
    assert activity_answer(plan_for(taken), None) == ([], "claim_not_held")
    assert activity_answer(plan_for(taken), other) == ([], "claim_not_held")
    twice = plan_for(taken, ticket_ids=(TICKET, TICKET))
    assert activity_answer(twice, own) == ([], "claim_not_held")
    assert activity_answer(plan_for(taken), own, attempt=2) == (
        [],
        "request_already_sent",
    )


async def _run_twice(taken: Any) -> tuple[int, list[int], bool, bool]:
    """Start the claim's workflow with a failing send, then start it again after it closed."""
    from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
        CloserRunVerdict,
    )
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        SprintCloserActivities,
        SprintCloserWorkflow,
    )

    ran = Ran(fails=True)
    acts = SprintCloserActivities(ran, CloserRunVerdict())
    started: list[tuple[str, str]] = []
    refused_again = wrong_id_refused = False
    async with await WorkflowEnvironment.start_time_skipping() as environment:
        client = environment.client
        with ThreadPoolExecutor(2) as pool:
            async with Worker(
                client,
                task_queue="q",
                workflows=[SprintCloserWorkflow],
                activities=[acts.list_tickets, acts.run_ticket, acts.run_verdict],
                activity_executor=pool,
            ):

                class Keeps:
                    async def execute_workflow(
                        self, name: str, plan: str, **options: Any
                    ) -> Any:
                        started.append((plan, options["id"]))
                        return await client.execute_workflow(name, plan, **options)

                await runtime_sprint_closer.close_once(
                    Keeps(),
                    taken,
                    "q",
                    plan_for(None, dry_run=True),
                    TICKET,
                    port=Recording(),
                    state_dir=Path("unused"),
                )
                plan, workflow_id = started[0]
                history = await client.get_workflow_handle(workflow_id).fetch_history()
                allowed = [
                    scheduled.retry_policy.maximum_attempts
                    for event in history.events
                    if (scheduled := event.activity_task_scheduled_event_attributes)
                    and scheduled.activity_type.name == "sprint_closer_ticket"
                ]
                try:
                    await client.execute_workflow(
                        "SprintCloserWorkflow",
                        plan,
                        id=workflow_id,
                        task_queue="q",
                        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    )
                except WorkflowAlreadyStartedError:
                    refused_again = True
                try:
                    await client.execute_workflow(
                        "SprintCloserWorkflow", plan, id="by-hand", task_queue="q"
                    )
                except WorkflowFailureError:
                    wrong_id_refused = True
    return len(ran.ran), allowed, refused_again, wrong_id_refused


def test_one_claim_one_request_has_one_run_and_one_attempt(store: Any) -> None:
    grant_at_seven(store)
    assert asyncio.run(_run_twice(store)) == (1, [1], True, True)
    assert stored(store)["state"] == "used"


def claimed_closer(store: Any, state_dir: Path, state: str) -> tuple[Any, Any]:
    """The real closer over the real ticket node, with a recording Linear."""
    description = "- [ ] AC1: the test passes -- falsifier: `uv run pytest tests/test_one.py -q` fails"
    tracker = closer_seam.Linear(description)
    tracker.state = state
    linear = closer_seam.linear_client(tracker, state_dir, approved=(TICKET,))
    bus = linear.run
    bus.approval = StrictApprovalReader()
    bus.claim_required = True
    live = sources_module.LiveSprintCloserSources(
        linear=linear,
        dod=cast(Any, closer_seam.Dod(closer_seam.passing())),
        closeout=closer_seam.AllowingCloseout(),
    )
    return live, tracker


@pytest.mark.parametrize("state", ["In Review", "Done"], ids=["open", "done-already"])
def test_one_claim_one_request_claimed_run_writes_nothing(
    state: str, store: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The reproduced second request: every new worker, with its own state, ran the claim and sent."""
    grant_at_seven(store)
    declare(monkeypatch, store)
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", closer_seam.OWNER)
    taken = claim(store)
    for worker in ("a", "b"):
        live, tracker = claimed_closer(store, tmp_path / worker, state)
        outcome = live.run_ticket(plan_for(taken), TICKET)
        assert tracker.writes == []
        assert outcome.commented is False
        assert outcome.close_report is not None
        assert outcome.close_report.requested is False
        assert (outcome.close_ready is None) is (state == "Done")


def test_one_claim_one_request_from_the_real_run_to_the_real_ticket_node(
    store: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grant_at_seven(store)
    declare(monkeypatch, store)
    monkeypatch.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", closer_seam.OWNER)
    taken = claim(store)
    live, tracker = claimed_closer(store, tmp_path, "In Review")
    ready = live.run_ticket(plan_for(taken), TICKET).close_ready
    port = closer_seam.linear_client(tracker, tmp_path, approved=(TICKET,)).run.call
    report = dispatch(store, port, taken, tmp_path, ready=ready)
    again = dispatch(store, port, taken, tmp_path, ready=ready)
    assert (report.changed_by_run, again.requested) == (True, False)
    assert tracker.writes == ["transition"]


def test_one_claim_one_request_limit_of_the_ticket_node_replay(tmp_path: Path) -> None:
    """Counted, not guaranteed: the ticket node remembers a delivery only for as long as its process lives."""
    description = "- [ ] AC1: the test passes -- falsifier: `uv run pytest tests/test_one.py -q` fails"
    tracker = closer_seam.Linear(description)
    request = {
        "operation": "comment",
        "ticket_id": "OMN-1",
        "body": "b",
        "idempotency_key": "k",
    }
    one_process = closer_seam.linear_client(tracker, tmp_path, approved=("OMN-1",)).run
    one_process(dict(request))
    one_process(dict(request))
    assert tracker.writes == ["comment"]
    restarted = closer_seam.linear_client(tracker, tmp_path, approved=("OMN-1",)).run
    restarted(dict(request))
    assert tracker.writes == ["comment", "comment"]
