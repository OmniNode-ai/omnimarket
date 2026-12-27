# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled refresh reads the snapshot topic to its end offset and says when it cannot (OMN-28081).

A host store reader that listened for a fixed window under a fresh group never reached the newest record of a long
topic, so a newly set value did not reach the host's snapshot. The log below holds versions of one overlay; the bus
double's window delivers only the first few, and the offset reader over the same log reads it to its end.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import (
    ModelOverlayStoreReading,
    ModelOverlayStoreRecord,
    document_digest,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    runtime_overlay_store_read as read,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import Broker
from tests.unit.nodes.node_overlay_store.support import SNAPSHOT_TOPIC, TABLE
from tests.unit.nodes.node_overlay_store.test_snapshot_bus_lane import _overlay

pytestmark = pytest.mark.unit

PER_WINDOW = 3
FIRST = datetime.now(UTC) - timedelta(hours=1)


def _version(revision: int) -> ModelOverlayStoreRecord:
    table = {**TABLE, "bus_lane": f"lane-{revision}"}
    return ModelOverlayStoreRecord(
        overlay_id="lab_hosts",
        digest=document_digest(table),
        document=table,
        source_ref=f"lab_hosts@v{revision}",
        loaded_by="test",
        loaded_at=FIRST + timedelta(minutes=revision),
        revision=revision,
    )


class Log:
    """One partition of the snapshot topic, read either by a short window or by offset."""

    def __init__(self, revisions: int) -> None:
        self.broker = Broker({(SNAPSHOT_TOPIC, 0): (0, [])})
        for revision in range(1, revisions + 1):
            self.append(revision)

    @property
    def values(self) -> list[bytes]:
        (held,) = self.broker.held.values()
        return held[1]

    def append(self, revision: int) -> None:
        self.values.append(_version(revision).model_dump_json().encode())

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        return None

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Awaitable[None]],
        group_id: str,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        for value in self.values[:PER_WINDOW]:
            await on_message(SimpleNamespace(value=value))

        async def stop() -> None:
            return None

        return stop


def _refresh(
    monkeypatch: pytest.MonkeyPatch, log: Log, root: Path
) -> ModelOverlayStoreReading:
    @contextlib.asynccontextmanager
    async def opened() -> AsyncIterator[Log]:
        yield log

    monkeypatch.setattr(read, "open_lane_bus", lambda **_: opened())
    monkeypatch.setattr(
        read,
        "bind_bus_record_reader",
        lambda _: KafkaBusRecordReader(log.broker.consumer),
        raising=False,
    )
    overlay = _overlay(snapshot_root=str(root), read_window_s=0.05)
    handler = read.build_handler(overlay, {"HOST": "host-a"})
    (reading,) = asyncio.run(handler.refresh_all())
    return reading


def _hold(root: Path, revision: int) -> None:
    FileOverlaySnapshot(root).write(_version(revision), written_at=FIRST)


def test_a_store_at_n_plus_1_replaces_a_snapshot_at_n_and_names_both_revisions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _hold(tmp_path, 8)
    reading = _refresh(monkeypatch, Log(9), tmp_path)
    assert reading.digest == _version(9).digest
    assert reading.store_error is None
    assert "lab_hosts: snapshot revision 8 replaced by store revision 9" in (
        reading.detail
    )
    assert read.exit_for((reading,)) == 0


def test_the_next_tick_reads_from_where_the_last_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = Log(9)
    _refresh(monkeypatch, log, tmp_path)
    quiet = _refresh(monkeypatch, log, tmp_path)
    assert quiet.store_error is None
    assert quiet.digest == _version(9).digest
    # An offset already read is not read again: the broker double is told to drop what it held.
    (partition,) = log.broker.held
    log.broker.held[partition] = (0, [b"not json"] * 9)
    log.append(10)
    later = _refresh(monkeypatch, log, tmp_path)
    assert later.store_error is None
    assert later.digest == _version(10).digest


def test_an_end_that_cannot_be_reached_fails_and_names_the_overlay_and_revision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _hold(tmp_path, 8)
    log = Log(9)
    log.broker.silent = True
    reading = _refresh(monkeypatch, log, tmp_path)
    assert reading.digest == _version(8).digest
    assert reading.store_error is not None
    assert reading.store_error.startswith(
        "not replaced: overlay lab_hosts: snapshot holds revision 8, "
        "store revision unread"
    )
    assert "not read to its end" in reading.store_error
    assert read.exit_for((reading,)) == read.EXIT_UNREADABLE


def test_a_newer_revision_that_cannot_be_taken_fails_and_names_both_revisions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _hold(tmp_path, 8)
    log = Log(8)
    broken = _version(9).model_dump(mode="json") | {"digest": "0" * 64}
    log.values.append(json.dumps(broken).encode())
    reading = _refresh(monkeypatch, log, tmp_path)
    assert reading.digest == _version(8).digest
    assert reading.store_error is not None
    assert reading.store_error.startswith(
        "not replaced: overlay lab_hosts: snapshot holds revision 8, store revision 9"
    )
    assert read.exit_for((reading,)) == read.EXIT_UNREADABLE
