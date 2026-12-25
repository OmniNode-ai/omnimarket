# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host's read of the settings store reaches the newest record when the replay outlasts the window (OMN-27098).

Under a fresh consumer group the snapshot topic replays from its earliest retained offset. Under launchd the replay
delivered 9,592 of 11,897 records in the 30 s window, so the landing controller read ``goal_scope_ticket_rule`` at
revision 26 (180 roots) and earlier at revision 24 (178 roots) while the store held revision 28 (183 roots). A reader that
asks to read to the end keeps listening while records still arrive, up to a bound; a reader that does not is unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.store_bus_snapshot import BusSnapshotOverlayStore

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.overlay-store.v1"
OVERLAY = "goal_scope_ticket_rule"


class _SlowReplayBus:
    """Delivers one record of the overlay every ``gap_s`` seconds, as a slow link replays a long topic."""

    def __init__(self, revisions: int, gap_s: float) -> None:
        self._revisions = revisions
        self._gap_s = gap_s

    async def subscribe(
        self,
        topic: str,
        *,
        on_message: Callable[[Any], Awaitable[None]],
        group_id: str,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        assert topic == TOPIC
        assert auto_offset_reset == "earliest"

        async def replay() -> None:
            for revision in range(1, self._revisions + 1):
                await asyncio.sleep(self._gap_s)
                record = {
                    "overlay_id": OVERLAY,
                    "revision": revision,
                    "loaded_at": f"2026-12-11T09:{revision % 60:02d}:00.{revision:06d}Z",
                    "document": {"revision": revision},
                }
                await on_message(SimpleNamespace(value=json.dumps(record).encode()))

        task = asyncio.create_task(replay())

        async def stop() -> None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        return stop


def _store(
    bus: _SlowReplayBus, idle_stop_s: float = 0.0, max_window_s: float = 0.0
) -> BusSnapshotOverlayStore:
    @contextlib.asynccontextmanager
    async def open_bus() -> AsyncIterator[Any]:
        yield bus

    return BusSnapshotOverlayStore(
        open_bus=open_bus,
        topic=TOPIC,
        group_prefix="host",
        window_s=0.3,
        idle_stop_s=idle_stop_s,
        max_window_s=max_window_s,
    )


async def _revision(store: BusSnapshotOverlayStore) -> int:
    record = await store.read_current(OVERLAY)
    assert record is not None
    return int(str(record["revision"]))


@pytest.mark.asyncio
async def test_a_replay_longer_than_the_window_is_read_to_its_end() -> None:
    store = _store(
        _SlowReplayBus(revisions=20, gap_s=0.05), idle_stop_s=0.3, max_window_s=10.0
    )
    assert await _revision(store) == 20


@pytest.mark.asyncio
async def test_the_bound_still_ends_a_replay_that_does_not_end() -> None:
    store = _store(
        _SlowReplayBus(revisions=1000, gap_s=0.05), idle_stop_s=0.3, max_window_s=0.8
    )
    assert 1 <= await _revision(store) < 1000


@pytest.mark.asyncio
async def test_a_reader_that_asks_for_no_idle_stop_listens_one_window_as_before() -> (
    None
):
    store = _store(_SlowReplayBus(revisions=20, gap_s=0.05))
    assert await _revision(store) < 20
