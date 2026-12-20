# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Consumer groups created per call are deleted when the call finishes (OMN-21996).

BusSnapshotOverlayStore and BusSnapshotSource each subscribe under a fresh group
``f"{prefix}.{uuid4().hex}"`` and never delete it, leaving an Empty consumer group on the broker
per call.  Both gain an optional ``group_deleter`` kwarg; after ``stop()`` they await
``group_deleter(bus, group_id)``.  When ``group_id`` is stable (given) the store never deletes it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.handlers.floor_projection.snapshot_source import BusSnapshotSource
from omnimarket.handlers.overlay_store.store_bus_snapshot import BusSnapshotOverlayStore

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.overlay-store.v1"
OVERLAY = "goal_scope_ticket_rule"


class _RecordingBus:
    """Records group ids into *live_groups* on subscribe, delivers one record then waits."""

    def __init__(self, live_groups: set[str]) -> None:
        self._live_groups = live_groups

    async def subscribe(
        self,
        topic: str,
        *,
        on_message: Callable[[Any], Awaitable[None]],
        group_id: str,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        self._live_groups.add(group_id)

        async def _deliver() -> None:
            record = {
                "overlay_id": OVERLAY,
                "revision": 1,
                "loaded_at": "2026-12-11T09:01:00.000001Z",
                "document": {"revision": 1},
            }
            await on_message(SimpleNamespace(value=json.dumps(record).encode()))
            await asyncio.sleep(30)

        task = asyncio.create_task(_deliver())

        async def stop() -> None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        return stop


class _RecordingDeleter:
    """Discards the group id from *live_groups* and records every call."""

    def __init__(self, live_groups: set[str]) -> None:
        self._live_groups = live_groups
        self.calls: list[tuple[Any, str]] = []

    async def __call__(self, bus: Any, group_id: str) -> None:
        self.calls.append((bus, group_id))
        self._live_groups.discard(group_id)


class _RaisingDeleter:
    """Always raises so we can verify the read is not affected."""

    async def __call__(self, bus: Any, group_id: str) -> None:
        raise RuntimeError("broker unreachable")


def _open_bus(bus: Any) -> Callable[[], Any]:
    @contextlib.asynccontextmanager
    async def open_bus() -> AsyncIterator[Any]:
        yield bus

    return open_bus


def _overlay_store(
    bus: Any,
    *,
    group_id: str | None = None,
    group_deleter: Callable[[Any, str], Awaitable[None]] | None = None,
) -> BusSnapshotOverlayStore:
    return BusSnapshotOverlayStore(
        open_bus=_open_bus(bus),
        topic=TOPIC,
        group_prefix="host",
        window_s=0.05,
        group_id=group_id,
        group_deleter=group_deleter,
    )


def _snapshot_source(
    bus: Any,
    *,
    group_deleter: Callable[[Any, str], Awaitable[None]] | None = None,
) -> BusSnapshotSource:
    return BusSnapshotSource(
        open_bus=_open_bus(bus),
        group_prefix="proj",
        window_s=0.05,
        group_deleter=group_deleter,
    )


@pytest.mark.asyncio
async def test_groups_per_call_overlay_store_read_current_deletes_groups() -> None:
    """Two read_current calls (with refresh between) leave live_groups empty."""
    live_groups: set[str] = set()
    bus = _RecordingBus(live_groups)
    deleter = _RecordingDeleter(live_groups)
    store = _overlay_store(bus, group_deleter=deleter)

    record = await store.read_current(OVERLAY)
    assert record is not None

    await store.refresh()
    record = await store.read_current(OVERLAY)
    assert record is not None

    assert live_groups == set()
    assert len(deleter.calls) == 2


@pytest.mark.asyncio
async def test_groups_per_call_snapshot_source_publications_deletes_groups() -> None:
    """Two publications calls leave live_groups empty."""
    live_groups: set[str] = set()
    bus = _RecordingBus(live_groups)
    deleter = _RecordingDeleter(live_groups)
    source = _snapshot_source(bus, group_deleter=deleter)

    result = await source.publications(TOPIC)
    assert len(result) >= 1

    result = await source.publications(TOPIC)
    assert len(result) >= 1

    assert live_groups == set()
    assert len(deleter.calls) == 2


@pytest.mark.asyncio
async def test_groups_per_call_stable_group_id_never_deletes() -> None:
    """A store with a stable group_id never calls the deleter and the group stays."""
    live_groups: set[str] = set()
    bus = _RecordingBus(live_groups)
    deleter = _RecordingDeleter(live_groups)
    store = _overlay_store(bus, group_id="stable-name", group_deleter=deleter)

    record = await store.read_current(OVERLAY)
    assert record is not None

    assert deleter.calls == []
    assert "stable-name" in live_groups


@pytest.mark.asyncio
async def test_groups_per_call_raising_deleter_does_not_fail_read() -> None:
    """A deleter that raises does not propagate the error to the caller."""
    live_groups: set[str] = set()
    bus = _RecordingBus(live_groups)
    store = _overlay_store(bus, group_deleter=_RaisingDeleter())

    record = await store.read_current(OVERLAY)
    assert record is not None


@pytest.mark.asyncio
async def test_groups_per_call_default_deleter_is_a_noop_on_a_bus_without_a_broker() -> (
    None
):
    """The default deleter leaves a bus with no broker address alone and the read still answers."""
    store = _overlay_store(_RecordingBus(set()))
    assert await store.read_current(OVERLAY) is not None
