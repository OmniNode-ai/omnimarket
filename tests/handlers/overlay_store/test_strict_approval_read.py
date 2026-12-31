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
import hashlib
import json
import os
import sys
import threading
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast
from uuid import uuid4

import asyncpg
import pytest
import yaml
from _pytest.mark import KeywordMatcher
from _pytest.mark.expression import Expression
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
from tests.nodes.node_sprint_closer_effect import closer_seam, listed_seam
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
                key="document",
                setting_path="document",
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


def stored_request(store: Any) -> Any:
    held = asyncio.run(store.read_current(RECORD))
    return held["document"]["entries"].get(TICKET, {}).get("request")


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
        "limits_revision": 1,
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
                limits_revision=1,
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
        self.judged: dict[str, Any] | None = dict(closer_seam.JUDGED)
        self.identifier: str | None = None
        self.writes: list[Any] = []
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
                    "result": {
                        "ticket_status": self.state,
                        "assignee": "",
                        "ticket_id": self.identifier or request.ticket_id,
                        "judged": self.judged if request.judging else None,
                    },
                },
            )
        self.writes.append(request)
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
        "expected": closer_seam.JUDGED,
        "ticket_state": "In Review",
        "assignee": "",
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


@pytest.mark.parametrize(
    "case",
    [
        "absent",
        "unread",
        "ticket_id",
        "issue_id",
        "state_id",
        "assignee_id",
        "updated_at",
    ],
)
def test_claimed_done_refuses_missing_or_stale_judgement(
    case: str, store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    ready = ready_for(taken, tmp_path)
    if case == "absent":
        ready = ready.model_copy(update={"expected": None})
    elif case == "unread":
        port.judged = None
    elif case == "ticket_id":
        port.identifier = "OMN-456"
    else:
        port.judged = {
            **closer_seam.JUDGED,
            case: "2026-12-02T00:00:00.000Z" if case == "updated_at" else "other",
        }
    report = dispatch(store, port, taken, tmp_path, ready=ready)
    assert not report.requested
    assert not port.sent
    assert "judged" in report.detail
    assert stored(store)["state"] == "claimed"
    assert recorded_verdict(tmp_path) is None


def test_claimed_done_prior_frozen_entry_round_trips_unchanged(
    store: Any, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelCloseFrozen,
    )

    grant_at_seven(store)
    taken = claim(store)
    assert dispatch(store, Recording(), taken, tmp_path).requested
    held = asyncio.run(store.read_current(RECORD))
    historical = dict(held["document"]["entries"][TICKET]["frozen"])
    assert historical.pop("expected") == closer_seam.JUDGED
    assert (
        ModelCloseFrozen.model_validate(historical).model_dump(mode="json")
        == historical
    )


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
    assert port.writes[0].expected.model_dump(mode="json") == closer_seam.JUDGED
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
    assert port.writes[0].expected.model_dump(mode="json") == closer_seam.JUDGED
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
    assert stored(store)["state"] == "used"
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


@pytest.mark.parametrize(
    "answer",
    ["replayed", "lost", "another-revision", "another-write-id", "another-record"],
)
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
            other = {
                "another-revision": {"revision": 42},
                "another-write-id": {"write_id": "another"},
                "another-record": {"overlay_id": "another"},
            }
            return reply.model_copy(update=other[answer])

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
    assert transition(call) == "no_claim"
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
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", "lane-under-test")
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
            limits=run_limits(),
            limits_revision=1,
        )
    )
    assert port.sent == (["transition"] if answers else [])
    assert stored(store)["state"] == "used"
    assert ("unknown_outcome" in report) is not answers


@pytest.mark.parametrize("verb", ["worker", "schedule", "seen-running"])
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

    publish_max_attempts = 1

    def __init__(self, fails: bool = False) -> None:
        self.ran: list[str] = []
        self.fails = fails

    def start_run(self, **_reader: bool) -> Any:
        return run_limits()

    def ticket_read_limits(self) -> Any:
        return sources_module.ModelSprintCloserLimits(
            activity_heartbeat_timeout_seconds=30,
            activity_heartbeat_interval_seconds=10.0,
        )

    def list_tickets(self, plan: Any) -> Any:
        return sources_module.ModelTicketSelection(ticket_ids=plan.ticket_ids)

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
                    limits=run_limits(),
                    limits_revision=1,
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
    assert ready is not None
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


# --- AC7 through the real starter --------------------------------------------
# close-once is run as an operator runs it. The stand-ins are the transport below the ticket call, which keeps the time
# check of the caller above it, and the Temporal client. A run is not made: the client answers what a run would.

LANE = "lane-under-test"
CALL_SECONDS = 7.5
LIMITS = "sprint_closer_limits"
LIMIT_VALUES: dict[str, Any] = {
    "check_timeout_s": 60,
    "verify_timeout_s": 120,
    "ticket_call_timeout_s": CALL_SECONDS,
    "projection_read_timeout_s": 5.0,
    "batch_width": 1,
    "run_budget_s": 600,
    "unrun_retry_wait_s": 0,
    "unrun_max_tries": 1,
    "unrun_write_reserve_s": 0,
}


def run_limits() -> Any:
    from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits

    return ModelSprintCloserRunLimits.model_validate(LIMIT_VALUES)


class Died(BaseException):
    """The process ends: nothing after it runs, so no ``except Exception`` may see it."""


class StandInBus:
    """A bus the real caller accepts; its terminals are answered at ``call_topics``."""

    async def publish(self, *_args: object, **_more: object) -> None:
        raise AssertionError("the stand-in answers before any publication")

    async def subscribe(self, *_args: object, **_more: object) -> None:
        raise AssertionError("the stand-in answers before any subscription")

    async def subscribe_ungrouped(self, *_args: object, **_more: object) -> None:
        raise AssertionError("the stand-in answers before any subscription")

    async def publish_envelope(self, *_args: object, **_more: object) -> None:
        raise AssertionError("the stand-in answers before any publication")

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None


class TicketSystem:
    """The ticket system behind the bus: it answers a repeated idempotency key with the first answer."""

    def __init__(self) -> None:
        self.state = "In Review"
        self.assignee: str | None = ""
        self.sent: list[str] = []
        self.keys: list[str] = []
        self.lanes: list[str] = []
        self.waits: list[float] = []
        self.answered: dict[str, Any] = {}
        self.open_raises: list[BaseException] = []
        self.close_raises: BaseException | None = None
        self.send_raises: BaseException | None = None
        self.terminal_codes: list[str] | None = None
        self.on_read: Any = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from omnimarket.delegated_test_loop import lane_bus
        from omnimarket.handlers.scm import handler_scm_dispatch

        system = self

        @contextlib.asynccontextmanager
        async def opener(
            *, bus: str, lane: str | None, kafka_bootstrap: str | None, root: Any
        ) -> AsyncIterator[object]:
            system.lanes.append(str(lane))
            if system.open_raises:
                raise system.open_raises.pop(0)
            yield StandInBus()
            if system.close_raises is not None and system.sent:
                raise system.close_raises

        async def call_topics(
            _caller: object, *, request: Any, timeout_s: float, **_more: Any
        ) -> Any:
            return system.answer(request, timeout_s)

        monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
        monkeypatch.setattr(
            handler_scm_dispatch.ScmBusCaller, "call_topics", call_topics
        )

    def answer(self, request: Any, timeout_s: float) -> Any:
        from omnimarket.models.scm import ModelScmTerminal

        self.waits.append(timeout_s)
        if request.operation.value == "read":
            if self.on_read is not None:
                then, self.on_read = self.on_read, None
                then()
            result: dict[str, Any] = {"ticket_status": self.state, "ticket_id": TICKET}
            if request.judging:
                result["judged"] = closer_seam.JUDGED
            if self.assignee is not None:
                result["assignee"] = self.assignee
            return ModelScmTerminal.model_construct(
                failed=False, payload={"outcome": "completed", "result": result}
            )
        key = str(request.idempotency_key)
        self.expected = request.expected
        self.keys.append(key)
        if key in self.answered:
            return self.answered[key]
        self.sent.append(request.operation.value)
        if self.send_raises is not None:
            raise self.send_raises
        if self.terminal_codes is not None:
            return ModelScmTerminal.model_construct(
                failed=True,
                payload={"outcome": "failed", "finding_codes": self.terminal_codes},
            )
        self.state = "Done"
        self.answered[key] = ModelScmTerminal.model_construct(
            failed=False, payload={"outcome": "completed", "result": {}}
        )
        return self.answered[key]


async def put_limits(store: Any, **more: Any) -> int:
    held = await store.read_current(LIMITS)
    based_on = 0 if held is None else int(held["revision"])
    document = {**LIMIT_VALUES, **more}
    now = datetime.now(UTC)
    await store.apply_write(
        ModelOverlayStoreWrite(
            overlay_id=LIMITS,
            digest=document_digest(document),
            document=document,
            source_ref="operator-set",
            loaded_by="test",
            loaded_at=now,
            operator_paths=("ticket_call_timeout_s",),
            write_id=str(uuid4()),
            based_on_revision=based_on,
            audit=ModelOverlaySettingAudit(
                overlay_id=LIMITS,
                key="ticket_call_timeout_s",
                setting_path="ticket_call_timeout_s",
                actor="test",
                previous_present=False,
                previous_value=None,
                new_value=document["ticket_call_timeout_s"],
                document_digest=document_digest(document),
                set_at=now,
            ),
        )
    )
    return based_on + 1


class Starter:
    """``close-once --live`` for TICKET, with the client that stands for the Temporal server."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        store: Any,
        capsys: pytest.CaptureFixture[str],
        *,
        lane: str | None = LANE,
        limits: bool = True,
    ) -> None:
        from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer

        self.runtime = runtime_sprint_closer
        self.store = store
        self.capsys = capsys
        self.home = tmp_path
        self.state_dir = tmp_path / "state"
        self.system = TicketSystem()
        self.system.install(monkeypatch)
        self.plans: list[Any] = []
        self.options: list[dict[str, Any]] = []
        self.before_answer: Any = None
        self.ready: dict[str, Any] = {}
        grant_at_seven(store)
        if limits:
            asyncio.run(put_limits(store))
        declare(monkeypatch, store)
        monkeypatch.setenv("KAFKA_MAX_RETRY_ATTEMPTS", "0")
        monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(self.state_dir))
        # A live plan is refused with an owner list that matches nobody (OMN-28562).
        monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", closer_seam.OWNER)
        if lane is None:
            monkeypatch.delenv("ONEX_SPRINT_CLOSER_BUS_LANE", raising=False)
        else:
            monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", lane)
        starter = self

        class Client:
            async def execute_workflow(
                self, name: str, plan: str, **options: Any
            ) -> str:
                starter.options.append(options)
                return await starter.run(plan, options["id"])

        async def client(_target: str, _namespace: str) -> Any:
            return Client()

        monkeypatch.setattr(runtime_sprint_closer, "_client", client)

    async def run(self, plan_json: str, workflow_id: str) -> str:
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelSprintCloserPlan,
            ModelSprintCloserRunResult,
            ModelTicketOutcome,
        )

        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        self.plans.append(plan)
        ready = {"assignee": "", "evidence_head": "repo@abc:path", **self.ready}
        if self.before_answer is not None:
            await self.before_answer()
        outcome = ModelTicketOutcome(
            ticket_id=TICKET,
            verdict="close",
            action="set_done",
            dry_run=False,
            close_ready=ready_for(plan.claim, self.state_dir, **ready),
        )
        return ModelSprintCloserRunResult(
            workflow_id=workflow_id, trigger="manual", outcomes=(outcome,)
        ).model_dump_json()

    def __call__(self) -> tuple[int, dict[str, Any], str]:
        argv = ["close-once", "--live", "--ticket", TICKET]
        try:
            code = self.runtime.main([*argv, "--omni-home", str(self.home)])
        except SystemExit as exc:
            code = int(str(exc.code))
        out, err = self.capsys.readouterr()
        lines = [line for line in out.splitlines() if line.startswith("{")]
        return code, json.loads(lines[-1]) if lines else {}, err

    def entry(self) -> dict[str, Any]:
        held = asyncio.run(self.store.read_current(RECORD))
        return cast("dict[str, Any]", held["document"]["entries"][TICKET])


def test_one_claim_one_request_at_the_starter_sends_exactly_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    code, report, _ = start()
    assert (code, report["dispatch"]["requested"]) == (0, True)
    assert start.system.sent == ["transition"]
    assert start.options[0]["id_reuse_policy"] is WorkflowIDReusePolicy.REJECT_DUPLICATE
    assert set(start.system.lanes) == {LANE}
    assert set(start.system.waits) == {CALL_SECONDS}
    entry = start.entry()
    assert (entry["state"], entry["limits_revision"]) == ("used", 1)
    claim = start.plans[0].claim
    assert claim.limits_revision == 1
    assert start.plans[0].limits.ticket_call_timeout_s == CALL_SECONDS
    assert start.system.keys == [f"{TICKET}:transition:{claim.write_id}"]
    frozen = entry["frozen"]
    assert frozen["expected"] == closer_seam.JUDGED
    assert (frozen["ticket_state"], frozen["assignee"]) == ("In Review", "")
    assert frozen["evidence_head"] == "repo@abc:path"
    assert (frozen["grant_revision"], frozen["claim_write_id"]) == (7, claim.write_id)
    assert frozen["limits_revision"] == 1
    assert frozen["verdict_home"] == sources_module.verdict_home_id(start.state_dir)
    assert len(frozen["verdict_digest"]) == 64
    # A second start, and a restart, find the grant used.
    again = start()
    assert again[0] == 1
    assert "used" in again[2]
    assert start.system.sent == ["transition"]


@pytest.mark.parametrize("lane", [None, "", "   "], ids=["absent", "empty", "blank"])
def test_one_claim_one_request_at_the_starter_refuses_a_missing_lane_before_the_claim(
    lane: str | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys, lane=lane)
    code, _, err = start()
    assert code == 2
    assert "ONEX_SPRINT_CLOSER_BUS_LANE" in err
    assert start.entry()["state"] == "approved"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


@pytest.mark.parametrize("road", ["composed", "through-the-read-node"])
def test_one_claim_one_request_at_the_starter_reads_the_approval_on_the_command_lane(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, road: str
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_strict_approval_read import (
        HandlerStrictApprovalRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
        closer_ticket_call,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
        StrictApprovalReader,
    )

    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]), bus_lane="loader-lane")
    reader = (
        None
        if road == "composed"
        else StrictApprovalReader(HandlerStrictApprovalRead().handle, bus_lane=LANE)
    )
    assert_granted(closer_ticket_call(LANE, reader).approval())
    assert lane.asked == [LANE]


def test_one_claim_one_request_the_closer_as_it_runs_reads_through_the_read_node(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_strict_approval_read import (
        HandlerStrictApprovalRead,
    )

    lane = use_lane(monkeypatch, tmp_path, Topic([grant(7)]), bus_lane="loader-lane")
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", LANE)
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_STATE_DIR", str(tmp_path / "state"))
    asked: list[Any] = []
    handle = HandlerStrictApprovalRead.handle

    def recording(self: HandlerStrictApprovalRead, request: Any) -> Any:
        asked.append(request)
        return handle(self, request)

    monkeypatch.setattr(HandlerStrictApprovalRead, "handle", recording)
    sources = runtime_sprint_closer.live_sources(tmp_path)
    assert_granted(cast(Any, sources.linear).run.approval())
    assert [request.bus_lane for request in asked] == [LANE]
    assert lane.asked == [LANE]


def test_one_claim_one_request_at_the_starter_has_no_lane_default_in_the_contract() -> (
    None
):
    contract = yaml.safe_load(
        (NODES / "node_sprint_closer_effect" / "contract.yaml").read_text("utf-8")
    )
    assert contract["env_dependencies"]["ONEX_SPRINT_CLOSER_BUS_LANE"]["default"] == ""
    with pytest.raises(RuntimeError, match="ONEX_SPRINT_CLOSER_BUS_LANE"):
        sources_module.closer_ticket_call("").publisher()


@pytest.mark.parametrize("fault", ["absent", "missing-a-value"])
def test_one_claim_one_request_at_the_starter_refuses_unread_limits_before_the_claim(
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys, limits=False)
    if fault == "missing-a-value":
        asyncio.run(put_limits(store, ticket_call_timeout_s=None))
    code, _, err = start()
    assert code == 1
    assert LIMITS in err
    assert start.entry()["state"] == "approved"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


def test_one_claim_one_request_at_the_starter_keeps_the_limits_it_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    read = store.read_current
    changed: list[int] = []

    async def read_then_change(overlay_id: str) -> Any:
        held = await read(overlay_id)
        if overlay_id == LIMITS and not changed:
            changed.append(0)
            changed[0] = await put_limits(store, ticket_call_timeout_s=99.0)
        return held

    monkeypatch.setattr(store, "read_current", read_then_change)
    code, _, _ = start()
    assert (code, changed) == (0, [2])
    assert set(start.system.waits) == {CALL_SECONDS}
    assert start.entry()["limits_revision"] == 1


@pytest.mark.parametrize(
    "fault",
    ["no-answer", "bus-error", "unknown-error", "done-unconfirmed", "teardown"],
)
def test_one_claim_one_request_at_the_starter_counts_an_unproven_failure_as_sent(
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.delegated_test_loop.lane_bus import LabRunBusError

    start = Starter(monkeypatch, tmp_path, store, capsys)
    if fault == "no-answer":
        start.system.send_raises = TimeoutError()
    elif fault == "bus-error":
        start.system.send_raises = LabRunBusError("the bus failed")
    elif fault == "unknown-error":
        start.system.send_raises = ValueError("something else")
    elif fault == "done-unconfirmed":
        start.system.terminal_codes = ["done_unconfirmed:read_back"]
    else:
        # The error an opening raises, raised while closing after the publication.
        start.system.close_raises = LabRunBusError("the bus failed")
    code, report, _ = start()
    assert code == 1
    assert report["unknown_outcome"]
    assert report["dispatch"]["requested"] is True
    assert start.entry()["state"] == "sending"
    assert start.system.sent == ["transition"]
    start.system.send_raises = start.system.close_raises = None
    start.system.terminal_codes = None
    start.system.state = "In Review"
    again = start()
    assert again[0] == 1
    assert "sending" in again[2]
    assert start.system.sent == ["transition"]


@pytest.mark.parametrize("opening", [1, 2], ids=["at-the-read", "at-the-send"])
def test_one_claim_one_request_at_the_starter_releases_a_claim_proved_unsent(
    opening: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.delegated_test_loop.lane_bus import LabRunBusError

    start = Starter(monkeypatch, tmp_path, store, capsys)
    if opening == 2:

        def then() -> None:
            start.system.open_raises = [LabRunBusError("no broker")]

        start.system.on_read = then
    else:
        start.system.open_raises = [LabRunBusError("no broker")]
    code, report, _ = start()
    assert code == 0
    assert report["dispatch"]["requested"] is False
    assert "unknown_outcome" not in report
    assert start.system.sent == []
    assert start.entry()["state"] == "approved"
    assert recorded_verdict(start.state_dir) is None
    code, _, _ = start()
    assert code == 0
    assert start.system.sent == ["transition"]
    assert start.entry()["state"] == "used"


def test_one_claim_one_request_at_the_starter_sends_nothing_after_the_process_ended(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    start.system.send_raises = Died()
    with pytest.raises(Died):
        start()
    assert start.entry()["state"] == "sending"
    start.system.send_raises = None
    code, _, err = start()
    assert code == 1
    assert "sending" in err
    assert start.system.sent == ["transition"]


def test_one_claim_one_request_at_the_starter_gives_a_new_grant_a_new_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    assert start()[0] == 0
    start.system.state = "In Review"
    asyncio.run(put(store, [TICKET], approved()))
    code, _, _ = start()
    assert code == 0
    assert start.system.sent == ["transition", "transition"]
    assert len(set(start.system.keys)) == 2
    assert start.system.state == "Done"


@pytest.mark.parametrize(
    "change", ["withdrawn", "moved", "reassigned", "assignee-unread"]
)
def test_one_claim_one_request_at_the_starter_reads_again_before_the_send(
    change: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)

    async def meanwhile() -> None:
        if change == "withdrawn":
            await put(store, [], {})
        elif change == "moved":
            start.system.state = "Backlog"
        elif change == "reassigned":
            start.system.assignee = "Someone Else"
        else:
            start.system.assignee = None

    start.before_answer = meanwhile
    code, report, _ = start()
    assert code == 0
    assert report["dispatch"]["requested"] is False
    assert report["dispatch"]["detail"]
    assert start.system.sent == []


def test_one_claim_one_request_at_the_starter_replays_no_newer_verdict(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    start = Starter(monkeypatch, tmp_path, store, capsys)

    async def newer() -> None:
        DoneVerdictStore(start.state_dir).put(TICKET, verdict_counts(failed=1))

    start.before_answer = newer
    assert start()[0] == 0
    assert recorded_verdict(start.state_dir) == verdict_counts()
    digest = hashlib.sha256(verdict_counts().model_dump_json().encode()).hexdigest()
    assert start.entry()["frozen"]["verdict_digest"] == digest


def test_one_claim_one_request_at_the_starter_from_two_starts_at_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    read = store.read_current
    both = threading.Barrier(2, timeout=20)
    held_back: list[int] = []

    async def read_together(overlay_id: str) -> Any:
        held = await read(overlay_id)
        if overlay_id == RECORD and len(held_back) < 2:
            held_back.append(1)
            await asyncio.to_thread(both.wait)
        return held

    monkeypatch.setattr(store, "read_current", read_together)
    argv = ["close-once", "--live", "--ticket", TICKET, "--omni-home", str(tmp_path)]
    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(start.runtime.main, [list(argv), list(argv)]))
    assert codes == [0, 1]
    assert start.system.sent == ["transition"]


def test_one_claim_one_request_at_the_starter_refuses_every_write_of_run_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: Any
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer

    grant_at_seven(store)
    declare(monkeypatch, store)
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", LANE)
    system = TicketSystem()
    system.install(monkeypatch)
    built = runtime_sprint_closer.live_sources(tmp_path).linear.run
    assert isinstance(built, BusTicketCall)
    built.timeout_seconds = CALL_SECONDS
    assert transition(built) == "no_claim"
    with pytest.raises(LiveWriteRefusedError) as refused:
        write(built)
    assert refused.value.decision.refusal == "no_claim"
    assert (system.sent, system.lanes) == ([], [])


# --- AC7: who the claimed run calls ready, and what the claim's end says -----

SOMEBODY_ELSE = "Somebody Else"
HELD_BECAUSE = "closeout decision: held by the case"


class HoldingCloseout(closer_seam.AllowingCloseout):
    """A closing decision that holds the ticket the eligibility rule would close."""

    def ask(self, **_facts: object) -> Any:
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelCloseoutRuling,
        )

        return ModelCloseoutRuling(may_close=False, missing=(HELD_BECAUSE,))


@pytest.mark.parametrize(
    ("case", "why"),
    [("another-owner", SOMEBODY_ELSE), ("held-by-decision", HELD_BECAUSE)],
)
def test_one_claim_one_request_claimed_run_is_not_ready(
    case: str,
    why: str,
    store: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    grant_at_seven(store)
    declare(monkeypatch, store)
    taken = claim(store)
    live, tracker = claimed_closer(store, tmp_path, "In Review")
    if case == "another-owner":
        tracker.assignee = SOMEBODY_ELSE
    else:
        live.closeout = HoldingCloseout()
    outcome = live.run_ticket(plan_for(taken), TICKET)
    assert outcome.close_ready is None
    assert tracker.writes == []
    assert outcome.close_report is not None
    assert why in outcome.close_report.detail


class RealRun(Starter):
    """``close-once`` whose run is the real claimed closer, run as the claim's activity."""

    def __init__(self, *args: Any, **more: Any) -> None:
        # The starter reads the owners from the variable the contract names.
        contract = yaml.safe_load(
            (NODES / "node_sprint_closer_effect" / "contract.yaml").read_text("utf-8")
        )
        args[0].setenv(
            contract["sprint_closer"]["owner_assignees_env"], closer_seam.OWNER
        )
        super().__init__(*args, **more)
        self.tracker: Any = None
        self.ticket_state = "In Review"
        self.closeout: Any = None
        self.system.assignee = closer_seam.OWNER

    async def run(self, plan_json: str, workflow_id: str) -> str:
        from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
            CloserRunVerdict,
        )
        from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
            SprintCloserActivities,
        )
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelSprintCloserPlan,
            ModelSprintCloserRunResult,
            ModelTicketOutcome,
        )

        self.plans.append(ModelSprintCloserPlan.model_validate_json(plan_json))
        live, self.tracker = claimed_closer(
            self.store, self.state_dir, self.ticket_state
        )
        if self.closeout is not None:
            live.closeout = self.closeout
        environment = ActivityEnvironment()
        environment.info = dataclasses.replace(
            environment.info, workflow_id=workflow_id, attempt=1
        )
        activities = SprintCloserActivities(live, CloserRunVerdict())
        raw = await asyncio.to_thread(
            environment.run, activities.run_ticket, plan_json, TICKET
        )
        if self.before_answer is not None:
            await self.before_answer()
        return ModelSprintCloserRunResult(
            workflow_id=workflow_id,
            trigger="manual",
            outcomes=(ModelTicketOutcome.model_validate_json(raw),),
        ).model_dump_json()


def test_one_claim_one_request_right_ticket_is_ready_and_sent_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = RealRun(monkeypatch, tmp_path, store, capsys)
    code, report, _ = start()
    outcome = json.loads(report["result"])["outcomes"][0]
    assert outcome["close_ready"] is not None, outcome
    assert outcome["close_ready"]["expected"] == closer_seam.JUDGED
    assert start.system.expected.model_dump(mode="json") == closer_seam.JUDGED
    assert (code, report["dispatch"]["requested"]) == (0, True)
    assert start.system.sent == ["transition"]
    assert start.tracker.writes == []
    entry = start.entry()
    assert (entry["state"], entry["request"]) == ("used", "answered")


def test_one_claim_one_request_names_every_ticket_of_a_single_close(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    argv = ["close-once", "--live", "--ticket", TICKET, "--ticket", "OMN-456"]
    with pytest.raises(SystemExit) as refused:
        start.runtime.main([*argv, "--omni-home", str(tmp_path)])
    err = capsys.readouterr().err
    assert refused.value.code == 2
    assert TICKET in err
    assert "OMN-456" in err
    assert start.entry()["state"] == "approved"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


@pytest.mark.parametrize("case", ["held-by-decision", "ticket-withdrawn"])
def test_one_claim_one_request_stores_an_end_with_no_request(
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = RealRun(monkeypatch, tmp_path, store, capsys)
    if case == "held-by-decision":
        start.closeout = HoldingCloseout()
    else:
        start.ticket_state = start.system.state = "Canceled"
    code, report, _ = start()
    assert code == 0
    assert "dispatch" not in report
    assert start.system.sent == []
    entry = start.entry()
    assert (entry["state"], entry["request"]) == ("used", "not_sent")


def test_one_claim_one_request_stores_a_lost_answer_apart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    start.system.send_raises = TimeoutError()
    assert start()[0] == 1
    entry = start.entry()
    assert (entry["state"], entry["request"]) == ("sending", "maybe_sent")


def test_one_claim_one_request_reads_an_entry_stored_before_the_field() -> None:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelSprintCloserApprovalEntry,
    )

    old = {
        "state": "used",
        "valid_until": LATER.isoformat(),
        "grant_revision": 7,
        "run_id": "r",
        "claim_write_id": "w",
        "claimed_at": LATER.isoformat(),
    }
    assert ModelSprintCloserApprovalEntry.model_validate(old).request is None
    with pytest.raises(ValueError, match="holds no claim"):
        ModelSprintCloserApprovalEntry.model_validate(
            {
                "state": "approved",
                "valid_until": LATER.isoformat(),
                "request": "not_sent",
            }
        )


@pytest.mark.parametrize("record_fails", [False, True], ids=["recorded", "unrecorded"])
def test_one_claim_one_request_stores_an_expiry_at_the_commit(
    record_fails: bool, store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    before = datetime.now(UTC)
    ticks = iter([before, before])

    class SecondWriteFails(Between):
        writes = 0

        async def apply_write(self, write: Any) -> Any:
            self.writes += 1
            if self.writes == 2:
                raise ConnectionError("the store is down")
            return await self.store.apply_write(write)

    held = SecondWriteFails(store, None) if record_fails else store
    report = dispatch(
        held, port, taken, tmp_path, clock=lambda: next(ticks, taken.valid_until)
    )
    assert "expired at its commit" in report.detail
    assert report.requested is False
    assert port.sent == []
    entry = {**stored(store), "request": stored_request(store)}
    if record_fails:
        assert (entry["state"], entry["request"]) == ("sending", "maybe_sent")
        assert "the store is down" in report.detail
    else:
        assert (entry["state"], entry["request"]) == ("used", "not_sent")


def test_one_claim_one_request_reports_a_send_it_could_not_record(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    read, write_record = store.read_current, store.apply_write

    async def down_after_send(overlay_id: str) -> Any:
        if start.system.sent:
            raise ConnectionError("the store is down")
        return await read(overlay_id)

    async def no_write_after_send(write: Any) -> Any:
        if start.system.sent:
            raise ConnectionError("the store is down")
        return await write_record(write)

    monkeypatch.setattr(store, "read_current", down_after_send)
    monkeypatch.setattr(store, "apply_write", no_write_after_send)
    code, report, _ = start()
    assert code == 1
    assert report["dispatch"]["requested"] is True
    assert report["dispatch"]["detail"].startswith("sent, not recorded")
    assert "the store is down" in report["dispatch"]["detail"]
    assert start.system.sent == ["transition"]
    monkeypatch.setattr(store, "read_current", read)
    entry = start.entry()
    assert (entry["state"], entry["request"]) == ("sending", "maybe_sent")


def test_one_claim_one_request_reports_an_end_it_could_not_record(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = RealRun(monkeypatch, tmp_path, store, capsys)
    start.closeout = HoldingCloseout()
    read = store.read_current

    async def down() -> None:
        async def refuse(_overlay_id: str) -> Any:
            raise ConnectionError("the store is down")

        monkeypatch.setattr(store, "read_current", refuse)

    start.before_answer = down
    code, report, _ = start()
    assert code == 1
    assert report["marked_used"] is False
    assert "the store is down" in report["record_error"]
    assert start.system.sent == []
    monkeypatch.setattr(store, "read_current", read)
    assert start.entry()["state"] == "claimed"


@pytest.mark.parametrize("moment", ["during-the-run", "during-the-send"])
def test_one_claim_one_request_leaves_a_new_grant_alone(
    moment: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)

    async def grant_again() -> None:
        await put(store, [TICKET], approved())

    if moment == "during-the-run":
        start.before_answer = grant_again
    else:
        answer = start.system.answer

        def granted_while_sending(request: Any, timeout_s: float) -> Any:
            if request.operation.value == "transition":
                with ThreadPoolExecutor(1) as pool:
                    pool.submit(asyncio.run, grant_again()).result(20)
            return answer(request, timeout_s)

        monkeypatch.setattr(start.system, "answer", granted_while_sending)
    code, report, _ = start()
    entry = start.entry()
    assert (entry["state"], entry.get("request")) == ("approved", None)
    if moment == "during-the-run":
        assert (code, start.system.sent) == (0, [])
    else:
        assert code == 1
        assert report["dispatch"]["detail"].startswith("sent, not recorded")
        assert start.system.sent == ["transition"]


@pytest.mark.parametrize(
    "change",
    [
        "missing-original",
        "changed-after-judging",
        "missing-after-judging",
        "another-ticket-judged",
        "another-ticket-after-judging",
    ],
)
def test_claimed_done_never_replaces_the_original_judgement(
    change: str, store: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    grant_at_seven(store)
    declare(monkeypatch, store)
    taken = claim(store)
    live, tracker = claimed_closer(store, tmp_path, "In Review")
    read = closer_seam.JudgedAnswers._read
    calls = 0

    def different_read(self: Any, request: Any) -> Any:
        nonlocal calls
        result = read(self, request)
        calls += 1
        if change == "missing-original" and calls == 1:
            return result.model_copy(update={"judged": None})
        if change == "changed-after-judging" and calls > 1:
            changed = result.judged.model_copy(
                update={"updated_at": "2026-12-02T00:00:00.000Z"}
            )
            return result.model_copy(update={"judged": changed})
        if change == "missing-after-judging" and calls > 1:
            return result.model_copy(update={"judged": None})
        if (change == "another-ticket-judged" and calls == 1) or (
            change == "another-ticket-after-judging" and calls > 1
        ):
            return result.model_copy(update={"ticket_id": "OMN-456"})
        return result

    monkeypatch.setattr(closer_seam.JudgedAnswers, "_read", different_read)
    outcome = live.run_ticket(plan_for(taken), TICKET)
    assert outcome.close_ready is None
    assert outcome.close_report is not None
    assert "judged" in outcome.close_report.detail
    assert tracker.writes == []


@pytest.mark.parametrize("change", ["reads-done", "reassigned"])
def test_one_claim_one_request_claimed_run_is_not_ready_once_the_ticket_changed(
    change: str, store: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The ticket changes between the read it was judged on and the read before the answer."""
    grant_at_seven(store)
    declare(monkeypatch, store)
    taken = claim(store)
    live, tracker = claimed_closer(store, tmp_path, "In Review")

    class Changes(closer_seam.AllowingCloseout):
        def ask(self, **facts: object) -> Any:
            if change == "reads-done":
                tracker.state = "Done"
            else:
                tracker.assignee = SOMEBODY_ELSE
            return super().ask(**facts)

    live.closeout = Changes()
    outcome = live.run_ticket(plan_for(taken), TICKET)
    assert outcome.close_ready is None
    assert tracker.writes == []
    assert outcome.close_report is not None
    why = "Done already" if change == "reads-done" else "reassigned"
    assert why in outcome.close_report.detail


def test_one_claim_one_request_takes_no_grant_the_list_no_longer_names(
    store: Any,
) -> None:
    asyncio.run(put(store, [], approved()))
    assert "no grant stands" in refused_claim(store)


def test_one_claim_one_request_refuses_a_grant_at_its_last_moment(store: Any) -> None:
    grant_at_seven(store)
    assert "expired" in refused_claim(store, now=LATER)


def test_one_claim_one_request_refuses_a_ready_answer_for_another_ticket(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()
    other = ready_for(taken, tmp_path, ticket_id="OMN-456")
    report = dispatch(store, port, taken, tmp_path, ready=other)
    assert report.detail == "the ready answer names another ticket"
    assert port.sent == []


def test_one_claim_one_request_stores_an_unsent_end_when_the_release_fails(
    store: Any, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        TicketNotSentError,
    )

    grant_at_seven(store)
    taken = claim(store)

    class SecondWriteFails(Between):
        writes = 0

        async def apply_write(self, write: Any) -> Any:
            self.writes += 1
            if self.writes == 2:
                raise ConnectionError("the store is down")
            return await self.store.apply_write(write)

    port = Recording(TicketNotSentError("no broker"))
    report = dispatch(SecondWriteFails(store, None), port, taken, tmp_path)
    assert report.requested is False
    assert "the claim stays spent" in report.detail
    assert (stored(store)["state"], stored_request(store)) == ("used", "not_sent")


@pytest.mark.parametrize(
    ("failed", "outcome"),
    [(True, "completed"), (False, "failed"), (False, None)],
    ids=["failed-terminal", "failed-outcome", "no-outcome"],
)
def test_one_claim_one_request_counts_only_a_completed_answer(
    failed: bool, outcome: str | None, store: Any, tmp_path: Path
) -> None:
    from omnimarket.models.scm import ModelScmTerminal

    grant_at_seven(store)
    taken = claim(store)
    port = Recording()

    def answers(request: Any) -> Any:
        if request.operation.value == "read":
            return port(request)
        return ModelScmTerminal.model_construct(
            failed=failed,
            payload={} if outcome is None else {"outcome": outcome},
        )

    report = dispatch(store, answers, taken, tmp_path)
    assert (report.requested, report.acknowledged, report.unknown_outcome) == (
        True,
        False,
        True,
    )
    assert (stored(store)["state"], stored_request(store)) == ("sending", "maybe_sent")


@pytest.mark.parametrize("held", ["used", "another-claim", "withdrawn"])
def test_one_claim_one_request_frees_no_grant_but_its_own_standing_one(
    held: str, store: Any, tmp_path: Path
) -> None:
    """A bus that does not open frees this claim's grant alone, and only one not used and not withdrawn."""
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        TicketNotSentError,
    )

    grant_at_seven(store)
    taken = claim(store)
    if held == "used":
        assert mark_used(store, taken) is True
    else:
        record = asyncio.run(store.read_current(RECORD))
        entry = record["document"]["entries"][TICKET]
        if held == "another-claim":
            entry = {**entry, "claim_write_id": "another"}
        tickets = [] if held == "withdrawn" else [TICKET]
        asyncio.run(put(store, tickets, {TICKET: entry}))
    before = stored(store)

    def unopened(_request: Any) -> Any:
        raise TicketNotSentError("no broker")

    report = dispatch(store, unopened, taken, tmp_path)
    assert "the claim stays spent" in report.detail
    assert stored(store) == before


def test_one_claim_one_request_of_a_withdrawn_grant_is_not_marked(
    store: Any,
) -> None:
    """The list no longer names the ticket: the claim's entry is left as it stands."""
    grant_at_seven(store)
    taken = claim(store)
    entry = asyncio.run(store.read_current(RECORD))["document"]["entries"][TICKET]
    asyncio.run(put(store, [], {TICKET: entry}))
    assert mark_used(store, taken) is False
    assert (stored(store)["state"], stored_request(store)) == ("claimed", None)


def test_one_claim_one_request_records_no_end_over_another_claim(
    store: Any, tmp_path: Path
) -> None:
    """Another claim holds the ticket by the time the answer is in: its entry is not touched."""
    grant_at_seven(store)
    taken = claim(store)
    port = Recording()

    def another_claim_sends(request: Any) -> Any:
        if request.operation.value != "read":
            record = asyncio.run(store.read_current(RECORD))
            entry = record["document"]["entries"][TICKET]
            asyncio.run(
                put(store, [TICKET], {TICKET: {**entry, "claim_write_id": "another"}})
            )
        return port(request)

    report = dispatch(store, another_claim_sends, taken, tmp_path)
    assert report.not_recorded is True
    assert report.detail.startswith("sent, not recorded")
    assert (stored(store)["state"], stored_request(store)) == ("sending", "maybe_sent")


def test_one_claim_one_request_at_the_starter_refuses_no_declared_store(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda _overlay_id: None
    )
    code, _, err = start()
    assert code == 2
    assert "declared settings store" in err
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


def test_one_claim_one_request_activity_serves_the_claims_ticket_alone(
    store: Any,
) -> None:
    """A direct run of the activity for a ticket the claim does not name reads nothing."""
    from omnimarket.nodes.node_closer_run_verdict_compute.handlers.handler_closer_run_verdict import (
        CloserRunVerdict,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        claim_workflow_id,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.temporal_sprint_closer import (
        SprintCloserActivities,
    )

    grant_at_seven(store)
    taken = claim(store)
    ran = Ran()
    environment = ActivityEnvironment()
    environment.info = dataclasses.replace(
        environment.info, workflow_id=claim_workflow_id(taken), attempt=1
    )
    raw = environment.run(
        SprintCloserActivities(ran, CloserRunVerdict()).run_ticket,
        plan_for(taken).model_dump_json(),
        "OMN-456",
    )
    assert (ran.ran, json.loads(raw)["write_refusal"]) == ([], "claim_not_held")


@pytest.mark.parametrize("revision", [True, 0, "8"], ids=["bool", "zero", "text"])
def test_highest_revision_decides_or_a_declared_record_is_unread(
    revision: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The declared store's revision is held to the same rule as one read from the log."""
    record = {
        "revision": revision,
        "document": {"approved_ticket_ids": [TICKET]},
    }
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda _overlay_id: object(),
    )
    monkeypatch.setattr(
        customer_path_settings, "read_store_record", lambda _store, _id: record
    )
    assert_unread(read(), "no whole number")


@pytest.mark.parametrize(
    ("floor", "answers"), [(7, True), (8, False)], ids=["at-it", "one-above"]
)
def test_read_anew_in_a_warm_worker_and_the_read_node_keeps_the_floor(
    floor: int, answers: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The read node holds its own answer to the revision the request says was seen."""
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_strict_approval_read import (
        HandlerStrictApprovalRead,
    )
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelStrictApprovalReadRequest,
    )

    use_lane(monkeypatch, tmp_path, Topic([grant(7)]))
    reading = HandlerStrictApprovalRead().handle(
        ModelStrictApprovalReadRequest(floor_revision=floor)
    )
    if answers:
        assert_granted(reading)
    else:
        assert_unread(reading, "is lower than 8 seen before")


def test_complete_read_or_unread_drops_what_one_fetch_brings_past_the_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One fetch answers the record inside the taken end and one stored after it: only the first counts."""
    one = Consumer.getmany

    async def both(self: Consumer, *partitions: Any, **more: Any) -> Any:
        found = await one(self, *partitions, **more)
        for partition, items in (await one(self, *partitions, **more)).items():
            found[partition] = [*found.get(partition, []), *items]
        return found

    monkeypatch.setattr(Consumer, "getmany", both)
    topic = Topic([grant(7)])
    topic.arrives_during_read = [withdrawal(8)]
    use_lane(monkeypatch, tmp_path, topic)
    assert_granted(read())


def test_highest_revision_decides_or_a_record_of_another_setting_under_the_key_is_unread(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key, value = grant(7)
    other = {**json.loads(value), "overlay_id": "another"}
    use_lane(monkeypatch, tmp_path, Topic([(key, json.dumps(other).encode())]))
    assert_unread(read(), "malformed record")


def test_read_anew_in_a_warm_worker_holds_a_late_answer_to_the_raised_floor() -> None:
    """A read that began before another one raised the floor cannot answer below it."""
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelLiveApprovalReading,
    )

    answers = iter([8, 7])
    reader = StrictApprovalReader(
        lambda _request: ModelLiveApprovalReading(
            approved_ticket_ids=(TICKET,), revision=next(answers)
        )
    )
    assert_granted(reader())
    assert_unread(reader(), "lower than 8")


def test_one_claim_one_request_at_the_starter_claims_nothing_without_the_live_flag(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    with pytest.raises(SystemExit) as refused:
        start.runtime.main(
            ["close-once", "--ticket", TICKET, "--omni-home", str(tmp_path)]
        )
    assert refused.value.code == 2
    assert start.entry()["state"] == "approved"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


# --- AC7: a person ends a claim whose run sent nothing, and every refusal says why ----------

REQUESTS: tuple[str | None, ...] = (None, "not_sent", "maybe_sent", "answered")
UNSENT = (None, "not_sent")


def entry_in(state: str, request: str | None, **more: Any) -> dict[str, Any]:
    """An entry as stored: an approved one holds no claim, every other one a whole claim."""
    held: dict[str, Any] = {"state": state, "valid_until": LATER.isoformat()}
    if state != "approved":
        held.update(
            grant_revision=7,
            run_id="run-a",
            claim_write_id="write-a",
            claimed_at=datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
            limits_revision=1,
        )
        if request is not None:
            held["request"] = request
    held.update(more)
    return held


def claim_a() -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
        ModelCloseClaim,
    )

    return ModelCloseClaim(
        ticket_id=TICKET,
        run_id="run-a",
        write_id="write-a",
        grant_revision=7,
        claimed_at=datetime(2026, 1, 1, tzinfo=UTC),
        valid_until=LATER,
        limits_revision=1,
    )


ENTRIES: tuple[tuple[str | None, str | None], ...] = (
    (None, None),
    ("approved", None),
    *(
        (state, request)
        for state in ("claimed", "sending", "used")
        for request in REQUESTS
    ),
)


def seeded_entry(
    store: Any, state: str | None, request: str | None, *names: str
) -> int:
    entries = {} if state is None else {TICKET: entry_in(state, request)}
    return asyncio.run(put(store, list(names), entries))


def raw_entry(store: Any) -> Any:
    held = asyncio.run(store.read_current(RECORD))
    return held["document"]["entries"].get(TICKET)


def settle(store: Any, revision: int) -> int:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        settle_claim,
    )

    return asyncio.run(
        settle_claim(
            store,
            ticket_id=TICKET,
            expected_revision=revision,
            write_id=str(uuid4()),
            now=datetime.now(UTC),
        )
    )


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "withdrawn"])
@pytest.mark.parametrize(("state", "request_value"), ENTRIES)
def test_one_claim_one_request_settle_table(
    state: str | None, request_value: str | None, listed: bool, store: Any
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        CloseClaimRefusedError,
    )

    names = (TICKET,) if listed else ()
    revision = seeded_entry(store, state, request_value, *names)
    before = raw_entry(store)
    if state == "claimed" and request_value in UNSENT:
        assert settle(store, revision) == revision + 1
        after = raw_entry(store)
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelSprintCloserApprovalEntry,
        )

        entry = ModelSprintCloserApprovalEntry.model_validate
        assert entry(after) == entry({**before, "state": "used", "request": "not_sent"})
        return
    with pytest.raises(CloseClaimRefusedError) as refusal:
        settle(store, revision)
    assert TICKET in str(refusal.value)
    assert (state or "no entry") in str(refusal.value)
    assert raw_entry(store) == before
    assert asyncio.run(store.read_current(RECORD))["revision"] == revision


def test_one_claim_one_request_settle_refuses_a_revision_moved_by_another_ticket(
    store: Any,
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        CloseClaimRefusedError,
    )

    read = seeded_entry(store, "claimed", None, TICKET)
    asyncio.run(
        put(
            store,
            [TICKET, "OMN-456"],
            {TICKET: entry_in("claimed", None), "OMN-456": entry_in("approved", None)},
        )
    )
    with pytest.raises(
        CloseClaimRefusedError, match=f"revision {read + 1}, not {read}"
    ):
        settle(store, read)
    assert raw_entry(store)["state"] == "claimed"


@pytest.mark.parametrize(("state", "request_value"), ENTRIES)
def test_one_claim_one_request_dispatch_mark_and_release_hold_one_eligibility_rule(
    state: str | None, request_value: str | None, store: Any, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        release_unsent_claim,
    )

    taken = claim_a()
    may = state == "claimed" and request_value in UNSENT

    seeded_entry(store, state, request_value, TICKET)
    before = raw_entry(store)
    port = Recording()
    dispatch(store, port, taken, tmp_path)
    assert port.sent == (["transition"] if may else [])
    if not may:
        assert raw_entry(store) == before

    seeded_entry(store, state, request_value, TICKET)
    before = raw_entry(store)
    assert mark_used(store, taken) is may
    if may:
        assert (raw_entry(store)["state"], stored_request(store)) == (
            "used",
            "not_sent",
        )
    else:
        assert raw_entry(store) == before

    seeded_entry(store, state, request_value, TICKET)
    before = raw_entry(store)
    released = asyncio.run(
        release_unsent_claim(store, taken, lambda: datetime.now(UTC))
    )
    # A sending entry is freed only by the failure proved before the send, which the caller holds.
    assert released is (may or state == "sending")
    if not released:
        assert raw_entry(store) == before


def close_once_of(start: Starter, *argv: str) -> tuple[int, str, str]:
    """``close-once`` with ``argv`` as typed: the exit code and both streams."""
    try:
        code = start.runtime.main(["close-once", *argv, "--omni-home", str(start.home)])
    except SystemExit as exc:
        code = int(str(exc.code))
    out, err = start.capsys.readouterr()
    return code, out, err


def test_one_claim_one_request_settle_command_ends_a_dead_run_and_allows_a_new_grant(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    claim(store)
    code, out, _ = close_once_of(start, "--settle", TICKET, "--expect-revision", "8")
    assert code == 0
    assert json.loads(out.splitlines()[-1]) == {"settled": TICKET, "revision": 9}
    assert (start.entry()["state"], start.entry()["request"]) == ("used", "not_sent")
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])
    again = close_once_of(start, "--settle", TICKET, "--expect-revision", "9")
    assert again[0] == 1
    assert "used" in again[2]
    assert TICKET in again[2]


@pytest.mark.parametrize(
    "argv",
    [
        ["--settle", TICKET, "--expect-revision", "8", "--live"],
        ["--settle", TICKET, "--expect-revision", "8", "--ticket", TICKET],
        ["--settle", TICKET],
        ["--settle", TICKET, "--settle", "OMN-456", "--expect-revision", "8"],
        ["--expect-revision", "8", "--live", "--ticket", TICKET],
    ],
    ids=["live", "ticket", "no-revision", "two-targets", "revision-alone"],
)
def test_one_claim_one_request_settle_refuses_conflicts_before_the_configuration(
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    claim(store)
    monkeypatch.setattr(start.runtime, "CONTRACT", tmp_path / "no-such-contract.yaml")
    code, _, err = close_once_of(start, *argv)
    assert code == 2
    assert "--settle" in err
    assert start.entry()["state"] == "claimed"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


def test_one_claim_one_request_at_the_starter_refuses_an_empty_owner_list_before_the_claim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", " , ")
    code, _, err = start()
    assert code == 1
    assert "no claim, no run" in err
    assert "owner_assignees is empty" in err
    assert start.entry()["state"] == "approved"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


def test_one_claim_one_request_at_the_starter_refuses_an_id_shaped_owner_before_the_claim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    monkeypatch.setenv("ONEX_SPRINT_OWNER_ASSIGNEES", str(uuid4()))
    code, _, err = start()
    assert code == 1
    assert "no claim, no run: " in err
    assert "owner_assignees holds 1 id-shaped entries" in err
    assert start.entry()["state"] == "approved"
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


@pytest.mark.parametrize(
    ("tickets", "entries", "why"),
    [
        ([], {}, "approval_empty"),
        (["OMN-456"], {}, "another_ticket"),
        (["123"], {}, "approval_only_contains_the_number"),
        ([TICKET], {TICKET: {"state": "approved"}}, "valid_until"),
    ],
    ids=["empty", "another", "number-only", "malformed"],
)
def test_one_claim_one_request_at_the_starter_says_which_approval_case_it_is(
    tickets: list[str],
    entries: dict[str, Any],
    why: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Starter(monkeypatch, tmp_path, store, capsys)
    asyncio.run(put(store, tickets, entries))
    code, _, err = start()
    assert code == 1
    assert "no claim, no run" in err
    assert why in err
    assert RECORD in err
    assert (start.system.lanes, start.system.sent, start.plans) == ([], [], [])


def test_one_claim_one_request_refuses_no_record_by_its_case(store: Any) -> None:
    said = refused_claim(store)
    assert "no_approval" in said
    assert RECORD in said


# --- AC7: the verdict is written after the commit and before the send -----------------------


def keeper(state_dir: Path) -> Any:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    return DoneVerdictStore(state_dir)


def test_one_claim_one_request_a_lost_commit_writes_no_verdict(
    store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    grant_at_seven(store)
    taken = claim(store)
    keeper(tmp_path).put(TICKET, verdict_counts(1))
    written: list[str] = []
    put_verdict = DoneVerdictStore.put
    monkeypatch.setattr(
        DoneVerdictStore,
        "put",
        lambda self, ticket, verdict: (
            written.append(ticket) or put_verdict(self, ticket, verdict)
        ),
    )
    port = Recording()

    class Settled(Between):
        async def apply_write(self, write: Any) -> Any:
            from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
                settle_claim,
            )

            await settle_claim(
                self.store,
                ticket_id=TICKET,
                expected_revision=write.based_on_revision,
                write_id=str(uuid4()),
                now=datetime.now(UTC),
            )
            return await self.store.apply_write(write)

    report = dispatch(Settled(store, None), port, taken, tmp_path)
    assert "not committed fresh" in report.detail
    assert port.sent == []
    assert written == []
    assert recorded_verdict(tmp_path) == verdict_counts(1)


@pytest.mark.parametrize("broken", ["read", "put"])
def test_one_claim_one_request_an_unwritten_verdict_sends_nothing(
    broken: str, store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    grant_at_seven(store)
    taken = claim(store)

    def fails(*_args: object) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(DoneVerdictStore, broken, fails)
    port = Recording()
    report = dispatch(store, port, taken, tmp_path)
    assert port.sent == []
    assert report.requested is False
    assert "nothing was sent, the grant stands again" in report.detail
    assert stored(store)["state"] == "approved"


def test_one_claim_one_request_an_expiry_during_the_verdict_puts_it_back(
    store: Any, tmp_path: Path
) -> None:
    grant_at_seven(store)
    taken = claim(store)
    keeper(tmp_path).put(TICKET, verdict_counts(1))
    port = Recording()
    before = datetime.now(UTC)

    def clock() -> datetime:
        # The time runs out while the new record is written, and not before.
        return LATER if recorded_verdict(tmp_path) == verdict_counts() else before

    report = dispatch(store, port, taken, tmp_path, clock=clock)
    assert port.sent == []
    assert "expired" in report.detail
    assert recorded_verdict(tmp_path) == verdict_counts(1)
    assert (stored(store)["state"], stored_request(store)) == ("used", "not_sent")


@pytest.mark.parametrize("failure", ["expiry", "unsent", "failed-terminal"])
def test_one_claim_one_request_reports_a_verdict_it_could_not_put_back(
    failure: str, store: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        TicketNotSentError,
    )
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
        DoneVerdictStore,
    )

    grant_at_seven(store)
    taken = claim(store)
    keeper(tmp_path).put(TICKET, verdict_counts(1))
    put_verdict = DoneVerdictStore.put
    calls: list[str] = []

    def second_fails(self: Any, ticket: str, verdict: Any) -> None:
        calls.append(ticket)
        if len(calls) == 2:
            raise OSError("the disk is full")
        put_verdict(self, ticket, verdict)

    monkeypatch.setattr(DoneVerdictStore, "put", second_fails)
    before = datetime.now(UTC)
    port = Recording()

    def clock() -> datetime:
        return LATER if failure == "expiry" and calls else before

    if failure == "unsent":
        port = Recording(then=TicketNotSentError("the bus did not open"))
    else:
        port = Recording(fails=True)
    report = dispatch(store, port, taken, tmp_path, clock=clock)
    assert "previous verdict was not put back" in report.detail
    assert port.sent == ([] if failure == "expiry" else ["transition"])
    assert (
        stored(store)["state"]
        == {
            "expiry": "used",
            "unsent": "approved",
            "failed-terminal": "sending",
        }[failure]
    )


# --- AC7: every order of the writers of one approval ---------------------------------------
# Each actor stops before each of its store reads, store writes and sends; the scheduler lets one go, and replays
# every choice it had. An actor named coarse stops once, so its own reads and writes happen together.

RUN_A, SETTLER, GRANTER, REMOVER, RUN_B = "a", "settle", "grant", "remove", "run-b"


class Scheduler:
    def __init__(self, prefix: list[int]) -> None:
        self.prefix = prefix
        self.waiting: dict[str, asyncio.Future[None]] = {}
        self.trace: list[tuple[int, int]] = []

    async def turn(self, actor: str) -> None:
        self.waiting[actor] = asyncio.get_running_loop().create_future()
        await self.waiting[actor]

    async def run(self, actors: dict[str, Any]) -> None:
        tasks = {name: asyncio.create_task(work) for name, work in actors.items()}
        while True:
            while any(
                not task.done() and name not in self.waiting
                for name, task in tasks.items()
            ):
                await asyncio.sleep(0.0001)
            enabled = sorted(self.waiting)
            if not enabled:
                break
            step = len(self.trace)
            choice = self.prefix[step] if step < len(self.prefix) else 0
            self.trace.append((choice, len(enabled)))
            self.waiting.pop(enabled[choice]).set_result(None)
        await asyncio.gather(*tasks.values())


class World:
    """One order: what each actor committed and sent."""

    def __init__(
        self,
        base: Any,
        order: Scheduler,
        state_dir: Path,
        fine: tuple[str, ...],
        lose: tuple[str, int] | None,
    ) -> None:
        self.base, self.order, self.state_dir = base, order, state_dir
        self.fine, self.lose = fine, lose
        self.writes: dict[str, int] = {}
        self.sent: list[tuple[str, str]] = []
        self.settled: list[str] = []
        self.approvals = 1
        self.next_is_new_approval = False

    def store(self, actor: str) -> Any:
        world = self

        class Gated:
            async def read_current(self, overlay_id: str) -> Any:
                if actor in world.fine:
                    await world.order.turn(actor)
                return await world.base.read_current(overlay_id)

            async def apply_write(self, write: Any) -> Any:
                if actor in world.fine:
                    await world.order.turn(actor)
                reply = await world.base.apply_write(write)
                if reply.outcome.value != "committed":
                    return reply
                if actor == SETTLER:
                    entry = write.document["entries"][TICKET]
                    world.settled.append(entry["claim_write_id"])
                if actor == GRANTER and world.next_is_new_approval:
                    world.approvals += 1
                world.writes[actor] = world.writes.get(actor, 0) + 1
                if world.lose == (actor, world.writes[actor]):
                    raise ConnectionError("the answer was lost")
                return reply

        return Gated()

    def port(self, actor: str) -> Any:
        loop = asyncio.get_running_loop()
        answer = Recording(moves=False)

        def call(request: Any) -> Any:
            if request.operation.value != "read":
                asyncio.run_coroutine_threadsafe(self.order.turn(actor), loop).result()
                claim_id = str(request.idempotency_key).rsplit(":", 1)[-1]
                self.sent.append((actor, claim_id))
            return answer(request)

        return call

    async def close(self, actor: str, taken: Any, failed: int) -> None:
        ready = ready_for(taken, self.state_dir, verdict=verdict_counts(failed))
        store = self.store(actor)
        await dispatch_async(
            store, self.port(actor), taken, self.state_dir, ready=ready
        )

    async def person(self, actor: str, document: dict[str, Any]) -> None:
        """A settings command: read, judge against what is held, write on the revision read."""
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelSprintCloserLiveApproval,
        )

        store = self.store(actor)
        # A lost answer is typed again, once.
        for _ in range(2):
            held = await store.read_current(RECORD)
            try:
                ModelSprintCloserLiveApproval.model_validate(
                    document, context={"live_document": held["document"]}
                )
            except ValueError:
                return
            before = held["document"]["entries"].get(TICKET, {}).get("state")
            self.next_is_new_approval = bool(document["entries"]) and (
                before != "approved"
            )
            try:
                await apply_document(store, document, int(held["revision"]))
            except ConnectionError:
                continue
            return

    async def settle(self) -> None:
        from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
            CloseClaimRefusedError,
            settle_claim,
        )

        store = self.store(SETTLER)
        # The person reads the revision, then types the command; a lost answer is typed again with the same
        # revision, then with the one read anew.
        read = int((await store.read_current(RECORD))["revision"])
        for _ in range(3):
            try:
                await settle_claim(
                    store,
                    ticket_id=TICKET,
                    expected_revision=read,
                    write_id=str(uuid4()),
                    now=datetime.now(UTC),
                )
                return
            except CloseClaimRefusedError as exc:
                if "outcome unknown" not in str(
                    exc
                ) and "nothing was written" not in str(exc):
                    return
            if self.lose is None or self.lose[0] != SETTLER:
                return
            read = int((await store.read_current(RECORD))["revision"])

    async def second_starter(self) -> None:
        from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
            CloseClaimRefusedError,
            claim_close,
        )

        try:
            taken = await claim_close(
                self.store(RUN_B),
                ticket_id=TICKET,
                run_id="run-b",
                write_id=str(uuid4()),
                now=datetime.now(UTC),
                limits_revision=1,
            )
        except CloseClaimRefusedError:
            return
        await self.close(RUN_B, taken, 1)


async def apply_document(store: Any, document: dict[str, Any], based_on: int) -> None:
    now = datetime.now(UTC)
    reply = await store.apply_write(
        ModelOverlayStoreWrite(
            overlay_id=RECORD,
            digest=document_digest(document),
            document=document,
            source_ref="operator-set",
            loaded_by="person",
            loaded_at=now,
            operator_paths=("entries",),
            write_id=str(uuid4()),
            based_on_revision=based_on,
            audit=ModelOverlaySettingAudit(
                overlay_id=RECORD,
                key="document",
                setting_path="document",
                actor="person",
                previous_present=False,
                previous_value=None,
                new_value=document["approved_ticket_ids"],
                document_digest=document_digest(document),
                set_at=now,
            ),
        )
    )
    assert reply is not None


def granted() -> dict[str, Any]:
    return {"approved_ticket_ids": [TICKET], "entries": approved()}


async def one_order(
    base: Any,
    prefix: list[int],
    state_dir: Path,
    others: tuple[str, ...],
    fine: tuple[str, ...],
    lose: tuple[str, int] | None,
) -> tuple[World, list[tuple[int, int]]]:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
        claim_close,
    )

    held = await base.read_current(RECORD)
    await apply_document(base, granted(), 0 if held is None else held["revision"])
    taken = await claim_close(
        base,
        ticket_id=TICKET,
        run_id="run-a",
        write_id=str(uuid4()),
        now=datetime.now(UTC),
        limits_revision=1,
    )
    (state_dir / "closer-done-verdicts.json").unlink(missing_ok=True)
    order = Scheduler(prefix)
    world = World(base, order, state_dir, fine, lose)

    async def from_one_turn(actor: str, work: Any) -> None:
        if actor not in fine:
            await order.turn(actor)
        await work

    builders = {
        SETTLER: lambda: world.settle(),
        GRANTER: lambda: world.person(GRANTER, granted()),
        REMOVER: lambda: world.person(
            REMOVER, {"approved_ticket_ids": [], "entries": {}}
        ),
        RUN_B: lambda: world.second_starter(),
    }
    actors = {RUN_A: world.close(RUN_A, taken, 0)}
    actors.update({name: from_one_turn(name, builders[name]()) for name in others})
    await order.run(actors)
    return world, order.trace


def judge(world: World, seen: dict[str, int]) -> None:
    """At most one request per approval, none from a run whose claim was settled, and the sender's record stands."""
    claims = [claim_id for _actor, claim_id in world.sent]
    assert len(claims) == len(set(claims)), world.order.trace
    assert len(claims) <= world.approvals, world.order.trace
    assert not set(claims) & set(world.settled), world.order.trace
    senders = [actor for actor, _claim_id in world.sent]
    record = recorded_verdict(world.state_dir)
    if senders:
        assert record == verdict_counts(1 if senders[-1] == RUN_B else 0), (
            senders,
            world.order.trace,
        )
    else:
        assert record is None, world.order.trace
    seen["orders"] += 1
    seen["settled"] += bool(world.settled)
    seen["sent"] += bool(senders)
    seen["both-sent"] += len(senders) == 2
    seen["settled-and-b-sent"] += bool(world.settled) and RUN_B in senders


def every_order(
    store: Any,
    state_dir: Path,
    others: tuple[str, ...],
    fine: tuple[str, ...],
    lose: tuple[str, int] | None = None,
) -> dict[str, int]:
    seen = dict.fromkeys(
        ("orders", "settled", "sent", "both-sent", "settled-and-b-sent"), 0
    )

    async def explore() -> None:
        pool = None
        base = store
        if isinstance(store, PerCallPostgres):
            pool = await asyncpg.create_pool(_dsn(store.database), min_size=1)
            base = PostgresOverlayStore(pool)
        try:
            prefix: list[int] = []
            while True:
                world, trace = await one_order(
                    base, prefix, state_dir, others, fine, lose
                )
                judge(world, seen)
                last = len(trace) - 1
                while last >= 0 and trace[last][0] + 1 >= trace[last][1]:
                    last -= 1
                if last < 0:
                    return
                prefix = [choice for choice, _ in trace[:last]] + [trace[last][0] + 1]
        finally:
            if pool is not None:
                await pool.close()

    asyncio.run(explore())
    return seen


@pytest.mark.parametrize(
    ("others", "fine"),
    [
        ((SETTLER,), (RUN_A, SETTLER)),
        ((GRANTER,), (RUN_A, GRANTER)),
        ((REMOVER,), (RUN_A, REMOVER)),
        ((RUN_B,), (RUN_A, RUN_B)),
        ((SETTLER, GRANTER), (RUN_A, SETTLER, GRANTER)),
        ((SETTLER, REMOVER), (RUN_A, SETTLER, REMOVER)),
        ((SETTLER, GRANTER, RUN_B), (RUN_A,)),
        ((SETTLER, GRANTER, REMOVER, RUN_B), (RUN_A,)),
    ],
    ids=[
        "settle",
        "grant",
        "remove",
        "second-starter",
        "settle-grant",
        "settle-remove",
        "settle-grant-run-b",
        "all",
    ],
)
def test_one_claim_one_request_in_every_order_of_the_writers(
    others: tuple[str, ...], fine: tuple[str, ...], store: Any, tmp_path: Path
) -> None:
    seen = every_order(store, tmp_path, others, fine)
    sys.stdout.write(f"orders {others} {seen}\n")
    assert seen["orders"] > 1
    assert seen["sent"] > 0
    if SETTLER in others:
        assert seen["settled"] > 0
    if RUN_B in others and GRANTER in others:
        assert seen["settled-and-b-sent"] > 0


@pytest.mark.parametrize(
    "lose",
    [
        (RUN_A, 1),
        (RUN_A, 2),
        (SETTLER, 1),
        (GRANTER, 1),
        (REMOVER, 1),
        (RUN_B, 1),
        (RUN_B, 2),
        (RUN_B, 3),
    ],
    ids=lambda lose: f"{lose[0]}-write-{lose[1]}",
)
def test_one_claim_one_request_in_every_order_with_a_lost_answer(
    lose: tuple[str, int], store: Any, tmp_path: Path
) -> None:
    others = (SETTLER, GRANTER, RUN_B)
    if lose[0] == REMOVER:
        others = (SETTLER, REMOVER)
    seen = every_order(store, tmp_path, others, (RUN_A,), lose)
    sys.stdout.write(f"orders lost={lose} {seen}\n")
    assert seen["orders"] > 1


JUDGED = "In Review"
# Closed states, open states a person parks a ticket in, and a move between two open states.
MOVED_TO = ("Canceled", "Duplicate", "Backlog", "Todo", "In Progress")


class Hooked(closer_seam.Dod):
    """dod_verify's run: what happens to the ticket while the checks run, then the next reading."""

    def __init__(self, during: Any, *readings: dict[str, Any]) -> None:
        super().__init__(closer_seam.passing())
        self.during = during
        self.readings = list(readings)
        self.calls = 0

    def run(self, ticket_id: str, deadline: float | None = None) -> Any:
        self.calls += 1
        self.during(self.calls)
        if self.readings:
            self.state = self.readings.pop(0)
        return super().run(ticket_id, deadline)


class Judged(Starter):
    """``close-once --live`` whose run is the real claimed run of the closer, not a written answer."""

    def __init__(self, *args: Any, **more: Any) -> None:
        super().__init__(*args, **more)
        self.tracker = closer_seam.Linear(
            "- [ ] AC1: the test passes -- falsifier: "
            "`uv run pytest tests/test_one.py -q` fails"
        )
        self.system.assignee = closer_seam.OWNER
        self.during_checks: Any = lambda _call: None
        self.during_decision: Any = lambda: None
        self.readings: tuple[dict[str, Any], ...] = ()
        self.outcome: Any = None

    def move(self, state: str) -> None:
        """One ticket: the closer's reads and the sender's read both see the move."""
        self.tracker.state = state
        self.system.state = state

    async def run(self, plan_json: str, workflow_id: str) -> str:
        from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
            ModelSprintCloserPlan,
            ModelSprintCloserRunResult,
        )

        plan = ModelSprintCloserPlan.model_validate_json(plan_json)
        self.plans.append(plan)
        judged = self

        class Deciding(closer_seam.AllowingCloseout):
            def ask(self, **facts: object) -> Any:
                judged.during_decision()
                return super().ask(**facts)

        linear = closer_seam.linear_client(
            self.tracker, self.state_dir, approved=(TICKET,)
        )
        linear.run.approval = StrictApprovalReader()
        linear.run.claim_required = True
        live = sources_module.LiveSprintCloserSources(
            linear=linear,
            dod=Hooked(self.during_checks, *self.readings),
            closeout=Deciding(),
        )
        self.outcome = await asyncio.to_thread(live.run_ticket, plan, TICKET)
        return ModelSprintCloserRunResult(
            workflow_id=workflow_id, trigger="manual", outcomes=(self.outcome,)
        ).model_dump_json()


def assert_held_back(start: Judged, judged: str, now: str) -> None:
    assert start.system.sent == [], "a moved ticket was sent a Done"
    assert start.outcome.close_ready is None, "a moved ticket was answered ready"
    detail = start.outcome.close_report.detail
    assert f"judged in state {judged}" in detail, detail
    assert f"now reads {now}" in detail, detail


@pytest.mark.parametrize("moment", ["during-the-checks", "during-the-decision"])
@pytest.mark.parametrize("state", MOVED_TO)
def test_one_claim_one_request_hands_on_no_ticket_that_moved_while_judged(
    state: str,
    moment: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Judged(monkeypatch, tmp_path, store, capsys)
    if moment == "during-the-checks":
        start.during_checks = lambda _call: start.move(state)
    else:
        start.during_decision = lambda: start.move(state)
    start()
    assert_held_back(start, JUDGED, state)


@pytest.mark.parametrize("moved_again", [False, True], ids=["stays", "moves-again"])
def test_one_claim_one_request_compares_with_the_reading_taken_after_the_wait(
    moved_again: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A wait replaces the first reading of the ticket: the judged state is the one read after it."""
    start = Judged(monkeypatch, tmp_path, store, capsys, limits=False)
    asyncio.run(put_limits(store, unrun_max_tries=2))
    unrun = closer_seam.passing()
    unrun["checks"][0].update(
        status="skipped",
        unverifiable_cause="product_clone_stale",
        message="PRODUCT_CLONE_NOT_FRESH: the check's cwd names a clone behind 1",
    )
    start.readings = (unrun, closer_seam.passing())
    # Moved during the first run of the checks, so the reread after the wait shows the new state.
    start.during_checks = lambda call: start.move("In Progress") if call == 1 else None
    if moved_again:
        start.during_decision = lambda: start.move("Todo")
    start()
    if moved_again:
        assert_held_back(start, "In Progress", "Todo")
    else:
        assert start.outcome.close_ready is not None, start.outcome.close_report.detail
        assert start.outcome.close_ready.ticket_state == "In Progress"
        assert start.system.sent == ["transition"]


@pytest.mark.parametrize("judged", [JUDGED, ""], ids=["read-before", "never-read"])
def test_one_claim_one_request_takes_an_empty_state_as_unread(
    judged: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Judged(monkeypatch, tmp_path, store, capsys)
    start.move(judged)
    start.during_decision = lambda: start.move("")
    start()
    assert_held_back(start, judged or "unread", "unread")


def test_one_claim_one_request_hands_on_no_ticket_whose_new_state_was_not_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Judged(monkeypatch, tmp_path, store, capsys)

    def stop_answering() -> None:
        async def fails(_issue_id: str) -> Any:
            raise ConnectionError("the ticket system is down")

        monkeypatch.setattr(start.tracker, "get_issue", fails)

    start.during_decision = stop_answering
    code, _, _ = start()
    assert code != 0
    assert start.outcome is None
    assert start.system.sent == []


@pytest.mark.parametrize("state", [JUDGED, "Todo"])
def test_one_claim_one_request_hands_on_a_ticket_whose_state_stood_still(
    state: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Judged(monkeypatch, tmp_path, store, capsys)
    start.move(state)
    code, report, _ = start()
    assert (code, report["dispatch"]["requested"]) == (0, True)
    assert start.outcome.close_ready.ticket_state == state
    assert start.system.sent == ["transition"]


@pytest.mark.parametrize("moment", ["during-the-checks", "during-the-decision"])
def test_one_claim_one_request_says_done_already_for_a_ticket_done_meanwhile(
    moment: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = Judged(monkeypatch, tmp_path, store, capsys)
    if moment == "during-the-checks":
        start.during_checks = lambda _call: start.move("Done")
    else:
        start.during_decision = lambda: start.move("Done")
    start()
    assert start.outcome.close_ready is None
    assert "Done already" in start.outcome.close_report.detail
    assert start.system.sent == []


# --- AC7: the run that chooses from the whole ticket list --------------------


class AskedList:
    """A list reader whose list holds TICKET, and that counts how often it was asked."""

    def __init__(self) -> None:
        self.asked = 0

    def handle(self, request: Any) -> Any:
        self.asked += 1
        return listed_seam.ListedRead((TICKET,)).handle(request)


def closer_as_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: Any
) -> tuple[TicketSystem, Any, AskedList]:
    from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer

    grant_at_seven(store)
    declare(monkeypatch, store)
    monkeypatch.setenv("ONEX_SPRINT_CLOSER_BUS_LANE", LANE)
    system = TicketSystem()
    system.install(monkeypatch)
    sources = runtime_sprint_closer.live_sources(tmp_path)
    names = AskedList()
    sources.ticket_list = names
    return system, sources, names


@pytest.mark.parametrize("named", [(), (TICKET,)], ids=["whole-list", "named"])
def test_one_claim_one_request_needs_a_claim_before_a_live_run_reads_a_ticket(
    named: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    store: Any,
) -> None:
    system, sources, names = closer_as_it_runs(monkeypatch, tmp_path, store)
    selection = sources.list_tickets(
        plan_for(None, ticket_ids=named, limits=run_limits())
    )
    assert selection.ticket_ids == (), "a live run with no claim was given tickets"
    assert "no claim" in (selection.list_unread or "")
    assert (names.asked, system.lanes, system.sent) == (0, [], [])


def test_one_claim_one_request_asks_the_same_claim_for_a_listed_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store: Any
) -> None:
    """The list only chooses: the ticket it chose is written by no road that a named ticket lacks."""
    system, sources, names = closer_as_it_runs(monkeypatch, tmp_path, store)
    dry = plan_for(None, dry_run=True, ticket_ids=(), limits=run_limits())
    assert sources.list_tickets(dry).ticket_ids == (TICKET,)
    built = sources.linear.run
    assert isinstance(built, BusTicketCall)
    built.timeout_seconds = CALL_SECONDS
    assert transition(built) == "no_claim", "a listed ticket was written with no claim"
    assert system.sent == []
    claimed = plan_for(claim(store), limits=run_limits())
    assert sources.list_tickets(claimed).ticket_ids == (TICKET,)
    assert names.asked == 1


_OLD_CONTRACT_SELECTORS: Final[tuple[tuple[str, int], ...]] = (
    ("complete_read_or_unread", 9),
    ("highest_revision_decides", 27),
    ("read_anew_in_a_warm_worker", 6),
    ("order_of_sources", 9),
    ("decision_point_is_stated", 2),
    ("one_claim_one_request", 203),
    ("one_claim_one_request_at_the_starter", 34),
    (
        "claimed_run_is_not_ready or right_ticket_is_ready or stores_an "
        "or names_every_ticket",
        11,
    ),
    (
        "one_claim_one_request and (settle or every_order or eligibility or verdict)",
        77,
    ),
    ("moved_while_judged or after_the_wait or empty_state or stood_still", 16),
    ("live_run_reads_a_ticket or asks_the_same_claim", 3),
    ("claimed_done", 13),
    ("only_the_genuine_notice", 14),
)


def test_the_criterion_selectors_keep_their_tests(
    request: pytest.FixtureRequest,
) -> None:
    """Every selector the ticket's contract named still selects as many tests as at the head.

    The contract's checks share one command that runs this whole file, so a deleted, renamed or
    skipped test would no longer leave a check red on its own; this guard is that red.
    """
    module = request.node.parent
    own = list(module.collect())
    assert own, "this file collected no tests of its own"
    for expression, at_least in _OLD_CONTRACT_SELECTORS:
        parsed = Expression.compile(expression)
        selected = [
            item for item in own if parsed.evaluate(KeywordMatcher.from_item(item))
        ]
        assert len(selected) >= at_least, (
            f"the old selector '{expression}' selects {len(selected)} tests here, "
            f"fewer than the {at_least} it selected at the head this guard was written at"
        )
        for item in selected:
            marks = {mark.name for mark in item.iter_markers()}
            assert not marks & {"skip", "xfail"}, (item.nodeid, sorted(marks))
