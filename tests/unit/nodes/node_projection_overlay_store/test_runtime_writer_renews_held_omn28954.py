# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The writer that runs inside a runtime publishes everything its table holds, and says when the topic holds less.

A broker that keeps records by time drops a setting nobody writes again. The broker here is the loopback with a
topic that can be emptied, the table is the in-memory store and the clock is a number the test moves.
"""

from __future__ import annotations

import json
import types
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_projection_overlay_store.handlers.handler_overlay_store_projection import (
    HandlerOverlayStoreProjectionRunner,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    LOADED_AT,
    LOADED_TOPIC,
    META,
    PROJECTION_NODE,
    SNAPSHOT_TOPIC,
    contract,
    default_load,
)

pytestmark = pytest.mark.unit

# An id no set may name: the renewal covers what the table holds, not a declared list.
SILENT = ("host_drift_declaration", "a_setting_nobody_writes_again")
ALARM_TOPIC = "onex.evt.omnimarket.overlay-store-topic-counted.v1"
INTERVAL = float(contract(PROJECTION_NODE)["writer"]["assert_held_every_s"])


def _record(overlay_id: str, revision: int) -> ModelOverlayStoreRecord:
    document = {"value": overlay_id}
    return ModelOverlayStoreRecord(
        overlay_id=overlay_id,
        digest=document_digest(document),
        document=document,
        source_ref="seed@abc123",
        loaded_by="loader",
        loaded_at=LOADED_AT,
        revision=revision,
    )


class Broker:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes | None, dict[str, Any]]] = []
        self.topic_ids: set[str] = set()

    async def publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        self.sent.append((topic, key, json.loads(value)))
        if topic == SNAPSHOT_TOPIC:
            self.topic_ids.add(json.loads(value)["overlay_id"])

    def on(self, topic: str) -> list[dict[str, Any]]:
        return [value for name, _, value in self.sent if name == topic]


class Runner(HandlerOverlayStoreProjectionRunner):
    def db_for(
        self, table: str, *, operation: Literal["read", "write"] = "write"
    ) -> Any:
        return types.SimpleNamespace(pool=None)

    async def _held_ids(self, table: Any) -> tuple[str, ...]:
        # The in-memory table answers what the Postgres query answers.
        return tuple(sorted(table._records))


class Lab:
    def __init__(self, mirror: InMemoryOverlayStore | None = None) -> None:
        self.table = InMemoryOverlayStore()
        self.broker = Broker()
        self.now = 1000.0
        self.runner = Runner(
            publish_keyed_fn=self.broker.publish,
            store_factory=lambda _pool: self.table,
            mirror_store_factory=lambda: mirror,
            monotonic=lambda: self.now,
            topic_ids_fn=self._topic_ids,
        )

    async def _topic_ids(self) -> Sequence[str]:
        return tuple(self.broker.topic_ids)

    async def hold(self, *records: ModelOverlayStoreRecord) -> None:
        for record in records:
            assert await self.table.adopt_version(record)

    async def deliver(self, load: Mapping[str, Any] | None = None) -> None:
        await self.runner.project_event(
            LOADED_TOPIC, dict(default_load() if load is None else load), META
        )

    def published_ids(self) -> set[str]:
        return {r["overlay_id"] for r in self.broker.on(SNAPSHOT_TOPIC)}


async def test_the_first_delivery_publishes_every_record_the_table_holds() -> None:
    lab = Lab()
    await lab.hold(_record(SILENT[0], 4), _record(SILENT[1], 12))
    await lab.deliver()
    assert set(SILENT) <= lab.published_ids()
    revisions = {r["overlay_id"]: r["revision"] for r in lab.broker.on(SNAPSHOT_TOPIC)}
    assert (revisions[SILENT[0]], revisions[SILENT[1]]) == (4, 12)


async def test_the_renewal_runs_again_only_once_the_interval_has_passed() -> None:
    lab = Lab()
    await lab.hold(_record(SILENT[0], 4))
    await lab.deliver()
    lab.broker.sent.clear()
    lab.now += INTERVAL - 1
    await lab.deliver()
    assert SILENT[0] not in lab.published_ids()
    lab.now += 2
    await lab.deliver()
    assert SILENT[0] in lab.published_ids()


async def test_a_record_the_readers_store_holds_at_a_newer_revision_is_not_overwritten() -> (
    None
):
    mirror = InMemoryOverlayStore()
    assert await mirror.adopt_version(_record(SILENT[0], 9))
    lab = Lab(mirror)
    await lab.hold(_record(SILENT[0], 4))
    await lab.deliver()
    sent = [r for r in lab.broker.on(SNAPSHOT_TOPIC) if r["overlay_id"] == SILENT[0]]
    assert [r["revision"] for r in sent] == [9]


async def test_a_topic_with_fewer_settings_than_the_table_raises_the_lab_alarm() -> (
    None
):
    lab = Lab()
    await lab.hold(_record(SILENT[0], 4), _record(SILENT[1], 12))
    await lab.deliver()
    (alarm,) = lab.broker.on(ALARM_TOPIC)
    assert alarm["outcome"] == "ALARM"
    assert "2 of 2" in alarm["alarms"][0]["detail"]
    lab.broker.sent.clear()
    lab.now += INTERVAL + 1
    await lab.deliver()
    assert [a["outcome"] for a in lab.broker.on(ALARM_TOPIC)] == ["OK"]


def test_the_snapshot_topic_is_declared_compacted_only() -> None:
    (declared,) = [
        e
        for e in contract(PROJECTION_NODE)["published_events"]
        if e["topic"] == SNAPSHOT_TOPIC
    ]
    assert declared["topic_config"]["kafka_config"]["cleanup.policy"] == "compact"


async def test_a_clean_read_finds_every_held_setting_before_and_after_a_round() -> None:
    lab = Lab()
    await lab.hold(*(_record(f"setting_{n}", n + 1) for n in range(40)))
    await lab.deliver()
    held = set(lab.table._records)
    before = set(lab.broker.topic_ids)
    assert before >= held - {default_load()["overlay_id"]}
    lab.now += INTERVAL + 1
    await lab.deliver()
    after = set(lab.broker.topic_ids)
    assert after == set(lab.table._records)
    assert len(after) == len(before) == 41
