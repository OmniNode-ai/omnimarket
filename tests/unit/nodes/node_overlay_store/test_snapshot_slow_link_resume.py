# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reader whose link reads only part of the snapshot topic in one tick still reaches the newest record (OMN-25529).

Recorded reading, one lab host, 2026-11-17 to 2026-11-18: the topic held 5,309 records and that host took 2,534 of them in its
20 s window, under a fresh consumer group each tick, so each tick answered with an old prefix of the log. The reader now
reads by offset to the topic's end and keeps where it stopped (OMN-28081); the link below answers a fixed number of
records to each read, as a slow link does.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.handlers.overlay_store import store_bus_to_end
from omnimarket.models.overlay_store import (
    EnumOverlayReadState,
    ModelOverlayStoreReadOverlay,
    ModelOverlayStoreRecord,
    document_digest,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    runtime_overlay_store_read as read,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import (
    Broker,
    Consumer,
)
from tests.unit.nodes.node_overlay_store.support import (
    SNAPSHOT_TOPIC,
    TABLE,
    FakeBus,
    Store,
    reader,
)

pytestmark = pytest.mark.unit

VERSIONS = 10
PER_TICK = 4
FIRST = datetime.now(UTC) - timedelta(hours=1)


@pytest.fixture(autouse=True)
def _times_of_this_test() -> None:
    """Take the time when the test runs: one taken at load ages past the limit."""
    global FIRST
    FIRST = datetime.now(UTC) - timedelta(hours=1)


def _version(n: int) -> ModelOverlayStoreRecord:
    table = {**TABLE, "bus_lane": f"lane-{n}"}
    return ModelOverlayStoreRecord(
        overlay_id="lab_hosts",
        digest=document_digest(table),
        document=table,
        source_ref=f"lab_hosts@v{n}",
        loaded_by="test",
        loaded_at=FIRST + timedelta(minutes=n),
    )


class SlowLink(Broker):
    """A broker that answers ``per_tick`` records to a read, then nothing: a link too slow for the whole log."""

    def __init__(self, per_tick: int) -> None:
        super().__init__({(SNAPSHOT_TOPIC, 0): (0, [])})
        self.per_tick = per_tick
        self.left = 0
        (self.log,) = (values for _, values in self.held.values())
        self.log.extend(_version(n).model_dump_json().encode() for n in range(VERSIONS))

    def consumer(self) -> Any:
        self.left = self.per_tick
        link = self

        class Slow(Consumer):
            async def getmany(
                self, *partitions: Any, timeout_ms: int, max_records: int | None
            ) -> Any:
                if link.left <= 0:
                    return {}
                found = await super().getmany(
                    *partitions, timeout_ms=timeout_ms, max_records=link.left
                )
                link.left -= sum(len(items) for items in found.values())
                return found

        return Slow(self)


def _tick(
    monkeypatch: pytest.MonkeyPatch,
    link: SlowLink,
    snapshot_root: Path,
    broker_name: str = "store-lane",
) -> Any:
    @contextlib.asynccontextmanager
    async def opened() -> AsyncIterator[object]:
        yield FakeBus()

    monkeypatch.setattr(read, "open_lane_bus", lambda **_: opened())
    monkeypatch.setattr(
        read,
        "bind_bus_record_reader",
        lambda _: KafkaBusRecordReader(link.consumer),
    )
    overlay = ModelOverlayStoreReadOverlay.model_validate(
        {
            "backend": "bus_snapshot",
            "bus_lane": broker_name,
            "snapshot_root": str(snapshot_root),
            "read_window_s": 0.05,
            "host_name_env": "HOST",
            "overlays": {"lab_hosts": {"stale_after_s": 21600, "on_stale": "read"}},
        }
    )
    handler = read.build_handler(overlay, {"HOST": "host-a"})
    return asyncio.run(handler.refresh_all())[0]


def test_each_tick_on_a_link_that_reads_part_of_the_log_continues_to_the_newest_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(store_bus_to_end, "_POLL_RECORDS", 2)
    link = SlowLink(PER_TICK)
    readings = [_tick(monkeypatch, link, tmp_path / "snap") for _ in range(3)]
    for early in readings[:-1]:
        assert early.store_error is not None
        assert "not read to its end" in early.store_error
        assert read.exit_for((early,)) == read.EXIT_UNREADABLE
    assert readings[-1].store_error is None
    assert readings[-1].digest == _version(VERSIONS - 1).digest


def test_a_tick_with_nothing_new_leaves_the_snapshot_and_reports_no_store_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    link = SlowLink(VERSIONS)
    _tick(monkeypatch, link, tmp_path / "snap")
    caught_up = _tick(monkeypatch, link, tmp_path / "snap")
    assert caught_up.digest == _version(VERSIONS - 1).digest
    assert caught_up.state is EnumOverlayReadState.FRESH
    assert caught_up.store_error is None


def test_the_offsets_of_another_broker_are_not_continued(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _tick(monkeypatch, SlowLink(VERSIONS), tmp_path / "snap")
    other = SlowLink(VERSIONS)
    other.log[:] = [_version(VERSIONS + 1).model_dump_json().encode()]
    reading = _tick(monkeypatch, other, tmp_path / "snap", "other-lane")
    assert reading.store_error is None
    assert reading.digest == _version(VERSIONS + 1).digest


def test_an_older_version_never_replaces_a_newer_snapshot(tmp_path: Path) -> None:
    newer = _version(8)
    older = _version(2)
    asyncio.run(
        reader(tmp_path, Store(newer.model_dump(mode="json"))).handle("lab_hosts")
    )
    reading = asyncio.run(
        reader(tmp_path, Store(older.model_dump(mode="json"))).handle("lab_hosts")
    )
    assert reading.digest == newer.digest
