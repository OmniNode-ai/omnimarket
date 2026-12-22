# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A set is applied before the loads queued ahead of it, and a load that brings nothing new is dropped (OMN-24028).

Measured 2026-12-22 on the lab: 590 loads stood in the writer's topic, 97 of 100 of them the record the store already held.
Each was written and published again, and a set behind them was answered after up to 2 h 47 min.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import pytest

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.projection.runner import MessageMeta
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import Broker
from tests.unit.nodes.node_projection_overlay_store.support import (
    LOADED_AT,
    LOADED_TOPIC,
    NOW,
    OVERLAY_ID,
    REPLY_TOPIC,
    SNAPSHOT_TOPIC,
    _Runner,
    default_document,
    default_load,
    set_write,
)

pytestmark = pytest.mark.unit


class Queue:
    """The writer's topic: records wait on the broker double, and ``step`` delivers the next one as the runtime does."""

    def __init__(self, *records: Mapping[str, Any], store: Any = None) -> None:
        self.broker = Broker({(LOADED_TOPIC, 0): (0, [])})
        self.store: Any = store or InMemoryOverlayStore()
        self.published: list[tuple[str, dict[str, Any]]] = []
        self.offset = 0
        self.now = 0.0
        self.runner = _Runner(
            publish_keyed_fn=self._publish,
            store_factory=lambda _pool: self.store,
            ahead_reader_factory=lambda: KafkaBusRecordReader(self.broker.consumer),
            monotonic=lambda: self.now,
        )
        for record in records:
            self.add(record)

    async def _publish(self, topic: str, key: bytes | None, value: bytes) -> None:
        self.published.append((topic, json.loads(value)))

    @property
    def values(self) -> list[bytes]:
        (held,) = self.broker.held.values()
        return held[1]

    def add(self, record: Mapping[str, Any]) -> None:
        self.values.append(json.dumps(record).encode())

    async def step(self) -> None:
        meta = MessageMeta(
            topic=LOADED_TOPIC, partition=0, offset=self.offset, fallback_id="f"
        )
        record = json.loads(self.values[self.offset])
        await self.runner.project_event(LOADED_TOPIC, record, meta)
        self.offset += 1
        self.now += 60.0

    def on(self, topic: str) -> list[dict[str, Any]]:
        return [body for name, body in self.published if name == topic]


def _load(
    minutes: float, document: Mapping[str, Any] | None = None, **more: Any
) -> dict[str, Any]:
    return {
        **default_load(document, loaded_at=LOADED_AT + timedelta(minutes=minutes)),
        **more,
    }


@pytest.mark.asyncio
async def test_a_set_behind_loads_is_answered_while_the_first_of_them_is_delivered() -> (
    None
):
    changed = [_load(n, {**default_document(), "owner": f"o{n}"}) for n in range(1, 5)]
    for n, load in enumerate(changed):
        load["overlay_id"] = f"other_{n}"
    queue = Queue(_load(0))
    await queue.step()
    for load in changed:
        queue.add(load)
    queue.add(set_write(write_id="w-1", based_on_revision=1))
    await queue.step()
    (reply,) = queue.on(REPLY_TOPIC)
    assert (reply["write_id"], reply["outcome"], reply["revision"]) == (
        "w-1",
        "committed",
        2,
    )
    # Its own turn answers it again and writes nothing a second time; the loads it passed are all applied.
    for _ in range(4):
        await queue.step()
    assert [r["replayed"] for r in queue.on(REPLY_TOPIC)] == [False, True]
    assert queue.store.audit_write_ids == ("w-1",)
    for n in range(4):
        assert await queue.store.read_current(f"other_{n}") is not None


@pytest.mark.asyncio
async def test_sets_keep_their_order_and_each_is_applied_once() -> None:
    queue = Queue(_load(0))
    await queue.step()
    queue.add(_load(20, overlay_id="other_one"))
    for n in range(1, 4):
        queue.add(
            set_write(
                write_id=f"w-{n}",
                based_on_revision=n,
                value=f"owner-{n}",
                loaded_at=NOW + timedelta(minutes=n),
            )
        )
    await queue.step()
    assert queue.store.audit_write_ids == ("w-1", "w-2", "w-3")
    held = await queue.store.read_current(OVERLAY_ID)
    assert held is not None
    assert held["document"]["owner"] == "owner-3"
    assert held["revision"] == 4
    for _ in range(3):
        await queue.step()
    assert queue.store.audit_write_ids == ("w-1", "w-2", "w-3")


@pytest.mark.asyncio
async def test_a_set_does_not_pass_a_load_of_its_own_overlay() -> None:
    """The set was built on the revision before the load, so the store answers it as it would have in its turn: a conflict."""
    queue = Queue(_load(0))
    await queue.step()
    queue.add(_load(18, overlay_id="other_one"))
    queue.add(_load(19, {**default_document(), "alarm_lane": "lane-new"}))
    queue.add(set_write(write_id="w-1", based_on_revision=1))
    await queue.step()
    held = await queue.store.read_current(OVERLAY_ID)
    assert held is not None
    assert held["document"]["alarm_lane"] == "lane-new"
    (reply,) = queue.on(REPLY_TOPIC)
    assert (reply["outcome"], reply["revision"]) == ("conflict", 2)


@pytest.mark.asyncio
async def test_a_repeat_of_what_the_store_holds_is_dropped_until_it_is_due() -> None:
    queue = Queue(_load(0), _load(5), _load(10), _load(20))
    await queue.step()
    assert len(queue.on(SNAPSHOT_TOPIC)) == 1
    await queue.step()
    await queue.step()
    assert len(queue.on(SNAPSHOT_TOPIC)) == 1
    held = await queue.store.read_current(OVERLAY_ID)
    assert held is not None
    assert datetime.fromisoformat(str(held["loaded_at"])) == LOADED_AT
    # Readers judge a record by its age, so one repeat in each period still renews it.
    await queue.step()
    assert len(queue.on(SNAPSHOT_TOPIC)) == 2


@pytest.mark.asyncio
async def test_a_repeat_is_dropped_after_an_operator_set_a_value_too() -> None:
    queue = Queue(_load(0), set_write(write_id="w-1", based_on_revision=1))
    await queue.step()
    await queue.step()
    before = len(queue.on(SNAPSHOT_TOPIC))
    queue.add(_load(25))  # five minutes after the set, from the same source revision
    await queue.step()
    assert len(queue.on(SNAPSHOT_TOPIC)) == before
    held = await queue.store.read_current(OVERLAY_ID)
    assert held is not None
    assert held["document"]["owner"] == "owner-b"


@pytest.mark.asyncio
async def test_a_load_older_than_what_the_store_holds_is_dropped() -> None:
    queue = Queue(_load(10), _load(3, {**default_document(), "owner": "older"}))
    await queue.step()
    await queue.step()
    assert len(queue.on(SNAPSHOT_TOPIC)) == 1


@pytest.mark.asyncio
async def test_a_load_delivered_again_is_published_again() -> None:
    """The first delivery stored it and failed before it published: the redelivery owes the readers the record."""
    queue = Queue(_load(0))
    await queue.step()
    queue.offset = 0
    await queue.step()
    assert len(queue.on(SNAPSHOT_TOPIC)) == 2


@pytest.mark.asyncio
async def test_a_log_that_cannot_be_read_ahead_still_applies_the_delivery() -> None:
    queue = Queue(_load(0))
    queue.broker.down = True
    await queue.step()
    assert await queue.store.read_current(OVERLAY_ID) is not None
