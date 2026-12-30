# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The set command's live read stays open until the snapshot topic goes quiet (OMN-27421).

A fresh consumer group replays the snapshot topic from the earliest retained offset, about 13,300 records in order, so the
newest record of an overlay comes last. A fixed window ended before it: 10,680 records were delivered in 30 s and the read
returned a host table record 107,204 s old, which the set refused as stale. The fake broker below delivers a stale record at
once and the fresh one only after the fixed window is over; the set succeeds only when the read waits for the topic to go quiet.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any

import pytest

from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlayStoreLoadOverlay,
    ModelOverlayWriteReply,
)
from omnimarket.nodes.node_overlay_setting_set_effect import runtime_overlay_setting_set
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    LiveRecordStaleError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    BOOT_SET,
    KEY,
    OVERLAY_ID,
    live_record,
)
from tests.unit.nodes.node_projection_overlay_store.support import REPLY_TOPIC

pytestmark = pytest.mark.unit

FIXED_WINDOW_S = 0.05
FRESH_AFTER_S = 0.3


class _Message:
    def __init__(self, value: bytes) -> None:
        self.value = value


class _Bus:
    """A broker whose snapshot replay delivers the stale record first and the fresh one after the fixed window."""

    def __init__(
        self, written: list[str], listeners: dict[str, Callable[[Any], Any]]
    ) -> None:
        self._written = written
        self._listeners = listeners

    async def __aenter__(self) -> _Bus:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Any],
        group_id: str,
        **_extra: Any,
    ) -> Callable[[], Any]:
        stale = live_record(loaded_at=datetime.now(UTC) - timedelta(days=3))
        fresh = live_record(loaded_at=datetime.now(UTC))
        await on_message(_Message(json.dumps(stale).encode()))

        async def later() -> None:
            await asyncio.sleep(FRESH_AFTER_S)
            await on_message(_Message(json.dumps(fresh).encode()))

        task = asyncio.ensure_future(later())

        async def stop() -> None:
            task.cancel()

        return stop

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Any]
    ) -> Callable[[], Any]:
        self._listeners[topic] = on_message

        async def stop() -> None:
            return None

        return stop

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        write = json.loads(value)
        self._written.append(write["write_id"])
        reply = ModelOverlayWriteReply(
            write_id=write["write_id"],
            overlay_id=write["overlay_id"],
            outcome=EnumOverlayWriteOutcome.COMMITTED,
            revision=1,
        )
        await self._listeners[REPLY_TOPIC](_Message(reply.model_dump_json().encode()))


def _set_once(
    monkeypatch: pytest.MonkeyPatch,
    *,
    idle_stop_s: float,
) -> list[str]:
    written: list[str] = []
    listeners: dict[str, Callable[[Any], Any]] = {}
    monkeypatch.setattr(
        runtime_overlay_setting_set,
        "open_lane_bus",
        lambda **_kw: _Bus(written, listeners),
    )
    contract = runtime_overlay_setting_set._contract()
    contract["config"]["read_idle_stop_s"] = idle_stop_s
    contract["config"]["read_max_window_s"] = 5.0
    monkeypatch.setattr(runtime_overlay_setting_set, "_contract", lambda: contract)
    request = ModelOverlaySettingSetRequest(
        overlay_id=OVERLAY_ID, key=KEY, value=BOOT_SET, actor=ACTOR
    )
    overlay = ModelOverlayStoreLoadOverlay(bus="kafka", bus_lane="dev", loaded_by="t")
    asyncio.run(
        runtime_overlay_setting_set._run(request, overlay, None, FIXED_WINDOW_S)
    )
    return written


def test_setting_set_live_read_reaches_the_newest_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = _set_once(monkeypatch, idle_stop_s=0.5)
    assert len(written) == 1


def test_setting_set_fixed_window_reads_the_stale_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Positive control: the same broker with the old fixed window (no idle stop) ends before the fresh record and the set refuses.
    with pytest.raises(LiveRecordStaleError):
        _set_once(monkeypatch, idle_stop_s=0.0)


def test_setting_set_read_contract_declares_idle_stop() -> None:
    config = runtime_overlay_setting_set._contract()["config"]
    assert float(config["read_idle_stop_s"]) > 0
    assert float(config["read_max_window_s"]) >= float(config["read_window_s"])
