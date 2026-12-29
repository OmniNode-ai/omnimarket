# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stand-in broker and store projection for ``close-once`` when no settings store is declared (OMN-28706).

Every byte goes through the command's real entry. Replaced are the lane's bus opener, the consumer with no group, the
ticket call below the time check, and the Temporal client. The stand-in projection keeps its table in the in-memory store,
which has the revision rules of the real one; a script says what it does with each write it receives.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml
from aiokafka.structs import ConsumerRecord, TopicPartition
from omnibase_infra.event_bus import kafka_transport
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.topics.topic_namespace import apply_topic_namespace

from omnimarket.handlers.overlay_store import bus_opener, declared_source
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import (
    ModelOverlayStoreRecord,
    ModelOverlayStoreWrite,
    ModelOverlayWriteReply,
)

# Taken at import, before the suite's own stand-in for a declared store replaces it.
REAL_RESOLVE = declared_source.resolve_declared_overlay_store

NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"
SETTINGS = yaml.safe_load(
    (NODES / "node_overlay_setting_set_effect" / "contract.yaml").read_text("utf-8")
)
WRITE_TOPIC = SETTINGS["event_bus"]["publish_topics"][0]
REPLY_TOPIC = SETTINGS["reply_read"]["topic"]
SNAPSHOT_TOPIC = SETTINGS["snapshot_read"]["topic"]
# The reply time the settings contract declares, shortened for the checks by the yaml wrapper in ``install``.
REPLY_S = 1.0


@dataclasses.dataclass
class Rec:
    key: bytes | None
    value: bytes
    visible_at: float = 0.0
    kind: str = "data"


class FakeConsumer:
    def __init__(self, broker: FakeBroker) -> None:
        self.broker = broker
        self.at: dict[TopicPartition, int] = {}

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def topics(self) -> set[str]:
        return set(self.broker.records)

    def partitions_for_topic(self, topic: str) -> set[int] | None:
        if topic not in self.broker.records:
            return None
        return set(range(len(self.broker.records[topic])))

    def assign(self, partitions: list[TopicPartition]) -> None:
        return None

    def seek(self, partition: TopicPartition, offset: int) -> None:
        self.at[partition] = offset

    async def position(self, partition: TopicPartition) -> int:
        return self.at[partition]

    async def beginning_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        return dict.fromkeys(partitions, 0)

    async def end_offsets(
        self, partitions: list[TopicPartition]
    ) -> dict[TopicPartition, int]:
        now = time.monotonic()
        result: dict[TopicPartition, int] = {}
        for p in partitions:
            count = 0
            for rec in self.broker.records[p.topic][p.partition]:
                if rec.visible_at <= now:
                    count += 1
                else:
                    break
            result[p] = count
        return result

    async def seek_to_end(self, *partitions: TopicPartition) -> None:
        offsets = await self.end_offsets(list(partitions))
        for p in partitions:
            self.at[p] = offsets[p]
        return

    async def getmany(
        self, *partitions: TopicPartition, timeout_ms: int, max_records: int | None
    ) -> dict[TopicPartition, list[ConsumerRecord[bytes, bytes]]]:
        found: dict[TopicPartition, list[ConsumerRecord[bytes, bytes]]] = {}
        remaining = max_records
        for partition in partitions:
            if remaining is not None and remaining <= 0:
                break
            held = self.broker.records[partition.topic][partition.partition]
            records: list[ConsumerRecord[bytes, bytes]] = []
            while self.at.get(partition, 0) < len(held):
                if remaining is not None and remaining <= 0:
                    break
                index = self.at[partition]
                rec = held[index]
                if rec.visible_at > time.monotonic():
                    break
                if rec.kind == "raise":
                    raise ConnectionError("FakeConsumer raise record")
                if rec.kind == "stall":
                    break
                if rec.kind == "jump":
                    self.at[partition] += 2
                    continue
                records.append(
                    ConsumerRecord(
                        topic=partition.topic,
                        partition=partition.partition,
                        offset=index,
                        timestamp=0,
                        timestamp_type=0,
                        key=rec.key,
                        value=rec.value,
                        checksum=None,
                        serialized_key_size=0,
                        serialized_value_size=0,
                        headers=(),
                    )
                )
                self.at[partition] += 1
                if remaining is not None:
                    remaining -= 1
            if records:
                found[partition] = records
        if not found:
            await asyncio.sleep(min(timeout_ms / 1000, 0.05))
        return found


@dataclasses.dataclass
class Sent:
    """One write as it reached the write topic."""

    lane: str
    key: bytes | None
    write: ModelOverlayStoreWrite
    raw: bytes
    at: datetime


@dataclasses.dataclass
class Fault:
    """What the stand-in projection does with one write. The default is the whole road: commit, snapshot, reply.

    ``commit`` false is a projection that never applies it; ``late`` applies it only when the test says so, after the
    reply time; ``snapshot`` false leaves the old snapshot; ``reply`` false loses the answer. ``replies`` turns the true
    reply into the records put on the reply topic instead; ``before`` runs before the write is applied.
    """

    commit: bool = True
    snapshot: bool = True
    reply: bool = True
    late: bool = False
    replies: Callable[[ModelOverlayWriteReply], list[Rec]] | None = None
    before: Callable[[], None] | None = None


def reply_rec(
    reply: ModelOverlayWriteReply,
    *,
    key: str | None = "write",
    delay: float = 0.0,
    **changed: object,
) -> Rec:
    """The reply as the projection puts it on the topic, with members changed, dropped (``...``) or keyed otherwise."""
    members = json.loads(reply.model_dump_json())
    for name, value in changed.items():
        if value is ...:
            members.pop(name, None)
        else:
            members[name] = value
    used = str(reply.write_id) if key == "write" else key
    return Rec(
        None if used is None else used.encode(),
        json.dumps(members).encode(),
        time.monotonic() + delay if delay else 0.0,
    )


def marker(kind: str, delay: float = 0.0) -> Rec:
    return Rec(b"marker", b"", time.monotonic() + delay if delay else 0.0, kind)


class FakeBroker:
    def __init__(self) -> None:
        self.table = InMemoryOverlayStore()
        self.records: dict[str, list[list[Rec]]] = {
            apply_topic_namespace(WRITE_TOPIC): [[]],
            apply_topic_namespace(REPLY_TOPIC): [[], []],
            apply_topic_namespace(SNAPSHOT_TOPIC): [[]],
        }
        self.sent: list[Sent] = []
        self.faults: dict[int, Fault] = {}
        self.held: list[ModelOverlayStoreWrite] = []
        self.opened_lanes: list[str] = []
        self.consumer_lanes: list[str] = []
        self.log: list[str] = []

    def add(self, topic: str, rec: Rec, partition: int = 0) -> None:
        self.records[apply_topic_namespace(topic)][partition].append(rec)

    async def publish_snapshot(self, overlay_id: str) -> None:
        current = await self.table.read_current(overlay_id)
        if current is None:
            return
        record = ModelOverlayStoreRecord.model_validate(current)
        self.add(
            SNAPSHOT_TOPIC,
            Rec(
                overlay_id.encode(),
                record.model_dump_json(exclude_defaults=True).encode(),
            ),
        )

    async def deliver(self, write: ModelOverlayStoreWrite, fault: Fault) -> None:
        if fault.before is not None:
            # The hook writes the table from its own thread, so it may run its own loop.
            await asyncio.to_thread(fault.before)
        if fault.late:
            self.held.append(write)
            return
        if not fault.commit:
            return
        reply = await self.table.apply_write(write)
        if fault.snapshot:
            await self.publish_snapshot(write.overlay_id)
        if not fault.reply:
            return
        records = fault.replies(reply) if fault.replies else [reply_rec(reply)]
        for rec in records:
            # The second partition: a reader of one partition only never sees it.
            self.add(REPLY_TOPIC, rec, partition=1)

    async def deliver_held(self) -> None:
        for write in self.held:
            await self.table.apply_write(write)
            await self.publish_snapshot(write.overlay_id)
        self.held = []


class FakeBus(EventBusKafka):
    """Passes for the lane's Kafka bus, so the reader by offset takes its real path."""

    def __init__(self, broker: FakeBroker, lane: str) -> None:
        self._broker = broker
        self._lane = lane

    @property
    def config(self) -> Any:
        return SimpleNamespace(lane=self._lane, bootstrap_servers="stand-in")

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        if apply_topic_namespace(topic) != apply_topic_namespace(WRITE_TOPIC):
            raise AssertionError(
                f"a claim publishes its write and nothing else, not {topic}"
            )
        write = ModelOverlayStoreWrite.model_validate_json(value)
        self._broker.log.append("publish")
        self._broker.sent.append(
            Sent(self._lane, key, write, bytes(value), datetime.now(UTC))
        )
        self._broker.add(WRITE_TOPIC, Rec(key, value))
        await self._broker.deliver(
            write, self._broker.faults.get(len(self._broker.sent), Fault())
        )

    async def publish_envelope(self, *_args: object, **_more: object) -> None:
        raise AssertionError("the write goes on the topic as it is, in no envelope")

    async def subscribe(self, *_args: object, **_more: object) -> Any:
        raise AssertionError(
            "the claim's reply is read by offset, not by a subscription"
        )

    async def subscribe_ungrouped(self, *_args: object, **_more: object) -> Any:
        raise AssertionError(
            "the claim's reply is read by offset, not by a subscription"
        )


def install(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    broker: FakeBroker,
    *,
    loader_lane: str,
    loader_bootstrap: str | None = None,
    reply_s: float = REPLY_S,
) -> None:
    """No store is declared; the loader's overlay names the lane; the bus of any lane is the stand-in."""
    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", REAL_RESOLVE)
    loader = tmp_path / "roots" / "node_overlay_store_load_effect"
    loader.mkdir(parents=True, exist_ok=True)
    declared = {"bus": "kafka", "loaded_by": "test", "bus_lane": loader_lane}
    if loader_bootstrap is not None:
        declared["kafka_bootstrap"] = loader_bootstrap
    (loader / "overlay.yaml").write_text(yaml.safe_dump(declared), "utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "roots"))
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)

    @contextlib.asynccontextmanager
    async def opener(
        *, bus: str, lane: str | None, kafka_bootstrap: str | None, root: Any
    ) -> AsyncIterator[FakeBus]:
        used = str(lane or kafka_bootstrap)
        broker.opened_lanes.append(used)
        yield FakeBus(broker, used)

    monkeypatch.setattr(bus_opener, "open_lab_run_bus", opener)

    def consumer(config: Any, group_id: str | None = None) -> FakeConsumer:
        assert group_id is None, "the reader joins no group"
        broker.consumer_lanes.append(config.lane)
        return FakeConsumer(broker)

    monkeypatch.setattr(kafka_transport, "create_offset_consumer", consumer)

    real_load = yaml.safe_load

    def short_reply_time(stream: Any) -> Any:
        loaded = real_load(stream)
        if isinstance(loaded, dict) and "reply_read" in loaded:
            config = cast("dict[str, Any]", loaded["config"])
            config["reply_timeout_s"] = reply_s
        return loaded

    monkeypatch.setattr(yaml, "safe_load", short_reply_time)


__all__ = [
    "REPLY_S",
    "REPLY_TOPIC",
    "SNAPSHOT_TOPIC",
    "WRITE_TOPIC",
    "FakeBroker",
    "Fault",
    "Rec",
    "Sent",
    "install",
    "marker",
    "reply_rec",
]
