# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17427: the hook cloud sender reads the settings store's snapshot to its end, so a store value is not ignored.

The sender's read listened for the contract's fixed 30 s window. A fresh consumer group replays the snapshot topic from its
earliest offset and an overlay's newest record comes last: measured 2026-12-21 the window delivered 8,007 of 11,814 records,
found no ``hook_cloud_capture`` record, and the sender took its bootstrap file (``batch_size`` 50) while the store held
revision 12 with ``batch_size`` 25. The record below is that revision 12, read from the store on 2026-12-21.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    HookCloudSettingsSource,
    snapshot_document,
    snapshot_store,
)
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    _contract,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.overlay-store.v1"
RECORDED = json.loads(
    (
        Path(__file__).parent
        / "fixtures"
        / "hook_cloud_capture_store_record_rev12.json"
    ).read_text(encoding="utf-8")
)


class _ReplayBus:
    """Replays filler records, then the recorded record of ``hook_cloud_capture`` last, each ``gap_s`` apart."""

    def __init__(self, fillers: int, gap_s: float) -> None:
        self._fillers = fillers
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
            for index in range(self._fillers):
                await asyncio.sleep(self._gap_s)
                filler = {
                    "overlay_id": f"other_overlay_{index}",
                    "revision": 1,
                    "loaded_at": "2026-12-21T04:00:00.000000Z",
                    "document": {"index": index},
                }
                await on_message(SimpleNamespace(value=json.dumps(filler).encode()))
            await asyncio.sleep(self._gap_s)
            await on_message(SimpleNamespace(value=json.dumps(RECORDED).encode()))

        task = asyncio.create_task(replay())

        async def stop() -> None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        return stop


def _open(bus: _ReplayBus) -> Callable[[], Any]:
    @contextlib.asynccontextmanager
    async def open_bus() -> AsyncIterator[Any]:
        yield bus

    return open_bus


def _contract_with(window_s: float) -> dict[str, Any]:
    """The live node contract's own settings, with the times scaled down so the replay outlasts the window in a test."""
    config = dict(_contract()["config"])
    config.update(read_window_s=window_s, read_idle_stop_s=0.3, read_max_window_s=10.0)
    return {"config": config, "snapshot_read": {"topic": TOPIC}}


def _clock() -> datetime:
    return datetime.fromisoformat(RECORDED["loaded_at"]) + timedelta(seconds=60)


def test_the_recorded_batch_size_is_read_when_the_replay_outlasts_the_window() -> None:
    # 30 fillers 0.02 s apart is 0.62 s of replay against a 0.3 s window: a window-only read never reaches the record.
    contract = _contract_with(window_s=0.3)
    store = snapshot_store(_open(_ReplayBus(30, 0.02)), contract, clock=_clock)
    document = snapshot_document(store, "hook_cloud_capture")
    assert document == RECORDED["document"]
    source = HookCloudSettingsSource(lambda: document, lambda: None)
    settings = source.read()
    assert (source.source, settings.batch_size) == ("store", 25)


def test_a_window_only_read_of_the_same_replay_misses_the_record() -> None:
    contract = _contract_with(window_s=0.3)
    contract["config"]["read_idle_stop_s"] = 0
    store = snapshot_store(_open(_ReplayBus(30, 0.02)), contract, clock=_clock)
    assert snapshot_document(store, "hook_cloud_capture") is None


def test_the_store_is_built_with_the_node_contracts_read_to_the_end_settings() -> None:
    contract = _contract()
    for key in ("read_idle_stop_s", "read_max_window_s", "read_tail_max_age_s"):
        assert float(contract["config"][key]) > 0
    # Builds from the live contract without a missing key.
    snapshot_store(_open(_ReplayBus(0, 0.0)), contract)
