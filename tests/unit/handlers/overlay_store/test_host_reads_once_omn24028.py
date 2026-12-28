# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every reader of the settings store on one host shares one copy of it, read from the log by position (OMN-24028).

Measured 2026-12-22 on the lab: ``onex settings get``, a set and the write guard's refresh each replayed the whole snapshot
topic through a consumer group of their own, 22,413 records one at a time, in 117 s; read by position to the log's end the
same topic took 4.4 s, and 0.08 s from where the last read had ended. A lane start that waited on such a read was cut at 120 s.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.handlers.overlay_store import store_bus_snapshot
from omnimarket.handlers.overlay_store.store_bus_snapshot import BusSnapshotOverlayStore
from omnimarket.handlers.overlay_store.store_bus_to_end import (
    OverlayStoreEndNotReachedError,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    Broker,
    Consumer,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.overlay-store.v1"
RULE = "goal_scope_ticket_rule"
FIRST = datetime(2026, 12, 22, tzinfo=UTC)


def _value(revision: int, overlay: str = RULE) -> bytes:
    return json.dumps(
        {
            "overlay_id": overlay,
            "revision": revision,
            "loaded_at": (FIRST + timedelta(minutes=revision)).isoformat(),
            "document": {"n": revision},
        }
    ).encode()


class Log:
    """The snapshot topic on a broker that counts the records it hands out and the groups that join."""

    def __init__(self, revisions: int) -> None:
        self.broker = Broker(
            {(TOPIC, 0): (0, [_value(n + 1) for n in range(revisions)])}
        )
        self.fetched = 0
        self.groups: list[str] = []
        self.wait_s = 0.0

    @property
    def values(self) -> list[bytes]:
        (held,) = self.broker.held.values()
        return held[1]

    def consumer(self) -> Any:
        log = self

        class Counting(Consumer):
            async def getmany(self, *partitions: Any, **asked: Any) -> Any:
                await asyncio.sleep(log.wait_s)
                found = await super().getmany(*partitions, **asked)
                log.fetched += sum(len(items) for items in found.values())
                return found

        return Counting(self.broker)

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Awaitable[None]],
        group_id: str,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        self.groups.append(group_id)

        async def stop() -> None:
            return None

        return stop


@pytest.fixture
def cursor(tmp_path: Path) -> Path:
    return tmp_path / "store" / "cursor.json"


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch, cursor: Path) -> Log:
    held = Log(9)
    monkeypatch.setattr(
        store_bus_snapshot,
        "log_reader_of",
        lambda _bus: (KafkaBusRecordReader(held.consumer), "broker-a"),
    )
    monkeypatch.setattr(
        store_bus_snapshot, "reader_cursor_path", lambda _env, _b: cursor
    )
    return held


def _store(log: Log, **more: Any) -> BusSnapshotOverlayStore:
    @contextlib.asynccontextmanager
    async def opened() -> AsyncIterator[Log]:
        yield log

    return BusSnapshotOverlayStore(
        open_bus=opened, topic=TOPIC, group_prefix="g", window_s=0.05, **more
    )


async def _revision(log: Log) -> int:
    record = await _store(log, max_window_s=20.0).read_current(RULE)
    assert record is not None
    return int(str(record["revision"]))


@pytest.mark.asyncio
async def test_a_read_reaches_the_logs_end_and_joins_no_group(log: Log) -> None:
    assert await _revision(log) == 9
    assert log.groups == []


@pytest.mark.asyncio
async def test_the_next_read_on_the_host_takes_only_the_records_since(log: Log) -> None:
    assert await _revision(log) == 9
    assert log.fetched == 9
    log.values.append(_value(10))
    assert await _revision(log) == 10
    assert log.fetched == 10


@pytest.mark.asyncio
async def test_a_hundred_reads_at_once_are_answered_by_at_most_two_reads_of_the_log(
    log: Log,
) -> None:
    log.wait_s = 0.05
    answers = await asyncio.gather(*(_revision(log) for _ in range(100)))
    assert set(answers) == {9}
    assert log.broker.opened <= 2
    assert log.fetched == 9


@pytest.mark.asyncio
async def test_a_read_that_began_before_a_write_does_not_answer_a_reader_that_asked_after_it(
    log: Log,
) -> None:
    log.wait_s = 0.1
    early = asyncio.create_task(_revision(log))
    await asyncio.sleep(0.05)
    log.values.append(_value(10))
    late = asyncio.create_task(_revision(log))
    assert await late == 10
    assert await early in (9, 10)


@pytest.mark.asyncio
async def test_a_log_whose_end_was_not_reached_answers_nothing_older(log: Log) -> None:
    log.broker.silent = True
    with pytest.raises(OverlayStoreEndNotReachedError):
        await _store(log, max_window_s=0.3).read_current(RULE)
    log.broker.silent = False
    log.wait_s = 5.0
    with pytest.raises(OverlayStoreEndNotReachedError):
        await _store(log, max_window_s=0.3).read_current(RULE)


@pytest.mark.asyncio
async def test_a_host_that_cannot_keep_a_copy_still_reads_the_store(
    log: Log, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocked = tmp_path / "a-file"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        store_bus_snapshot, "reader_cursor_path", lambda _env, _b: blocked / "c.json"
    )
    assert await _revision(log) == 9
    monkeypatch.setattr(store_bus_snapshot, "reader_cursor_path", lambda _env, _b: None)
    assert await _revision(log) == 9


@pytest.mark.asyncio
async def test_a_stable_group_still_resumes_by_its_group(log: Log) -> None:
    await _store(log, group_id="stable").read_current(RULE)
    assert log.groups == ["stable"]
