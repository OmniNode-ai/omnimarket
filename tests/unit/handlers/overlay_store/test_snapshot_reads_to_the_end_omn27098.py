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
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from omnimarket.handlers.goal_scope_overlay import (
    GOAL_RULE_OVERLAY_ID,
    load_goal_ticket_rule,
)
from omnimarket.handlers.overlay_store.store_bus_snapshot import BusSnapshotOverlayStore
from omnimarket.nodes.node_goal_scope_admission_compute.tests.test_goal_scope_overlay_store_first import (
    put,
    rule_text,
)
from omnimarket.nodes.node_work_state_projection_effect.runtime_work_state import (
    _read_yaml_overlay,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.overlay-store.v1"
OVERLAY = GOAL_RULE_OVERLAY_ID


class _SlowReplayBus:
    """Delivers one record of the overlay every ``gap_s`` seconds, as a slow link replays a long topic."""

    def __init__(
        self,
        revisions: int,
        gap_s: float,
        document: Callable[[int], dict[str, Any]] | None = None,
    ) -> None:
        self._revisions = revisions
        self._gap_s = gap_s
        self._document = document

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
                    "document": self._document(revision)
                    if self._document is not None
                    else {"revision": revision},
                }
                await on_message(SimpleNamespace(value=json.dumps(record).encode()))

        task = asyncio.create_task(replay())

        async def stop() -> None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        return stop


def _store(bus: _SlowReplayBus, **options: float) -> BusSnapshotOverlayStore:
    @contextlib.asynccontextmanager
    async def open_bus() -> AsyncIterator[Any]:
        yield bus

    return BusSnapshotOverlayStore(
        open_bus=open_bus,
        topic=TOPIC,
        group_prefix="host",
        window_s=0.3,
        **options,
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


def test_goal_scope_loaders_return_all_178_roots_on_ten_reads(tmp_path: Path) -> None:
    roots = tuple(f"OMN-{number}" for number in range(1000, 1178))
    old_document = yaml.safe_load(rule_text(*roots[:99]))
    new_rule = rule_text(*roots)
    new_document = yaml.safe_load(new_rule)
    declared = tmp_path / "declared"
    put(declared, OVERLAY, new_rule)
    environ = {"ONEX_SKILL_OVERLAY_ROOTS": str(declared), "HOME": str(tmp_path)}

    def document(revision: int) -> dict[str, Any]:
        return new_document if revision == 10 else old_document

    # The controller also enables replay only when the installed reader supports it.
    options = {}
    if "idle_stop_s" in inspect.signature(BusSnapshotOverlayStore).parameters:
        options = {"idle_stop_s": 0.15, "max_window_s": 2.0}

    for _ in range(10):
        store = _store(
            _SlowReplayBus(revisions=10, gap_s=0.035, document=document),
            **options,
        )
        landing_rule = load_goal_ticket_rule(environ, store=store)
        throughput_rule = _read_yaml_overlay(
            OVERLAY, "ONEX_GOAL_SCOPE_TICKET_RULE_OVERLAY", environ, declared_only=True
        )

        assert landing_rule is not None
        assert len(landing_rule.roots) == 178
        assert landing_rule.roots == set(roots)
        assert throughput_rule is not None
        assert throughput_rule["ticket_roots"] == list(roots)
