# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The set command's reply read joins no consumer group (OMN-21430).

One set is a one-shot request and reply: it publishes a write and reads the store's answer once. A group per call
left one Empty group on the broker for every write, never cleaned up. The reply is read with a group-less
subscription, which commits nothing and leaves nothing behind. The live-record read is a separate subscription and
is not covered here.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

import pytest

from omnimarket.models.overlay_store import (
    EnumOverlayWriteOutcome,
    ModelOverlayStoreLoadOverlay,
    ModelOverlayWriteReply,
)
from omnimarket.nodes.node_overlay_setting_set_effect import runtime_overlay_setting_set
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


class _Bus:
    def __init__(self) -> None:
        self.grouped: list[tuple[str, str]] = []
        self.ungrouped: list[str] = []
        self.listeners: dict[str, Callable[[Any], Any]] = {}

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
        self.grouped.append((topic, group_id))

        class _Message:
            value = json.dumps(live_record(loaded_at=datetime.now(UTC))).encode()

        await on_message(_Message())

        async def stop() -> None:
            return None

        return stop

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Any]
    ) -> Callable[[], Any]:
        self.ungrouped.append(topic)
        self.listeners[topic] = on_message

        async def stop() -> None:
            return None

        return stop

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        write = json.loads(value)

        class _Reply:
            pass

        reply = _Reply()
        reply.value = (  # type: ignore[attr-defined]
            ModelOverlayWriteReply(
                write_id=write["write_id"],
                overlay_id=write["overlay_id"],
                outcome=EnumOverlayWriteOutcome.COMMITTED,
                revision=1,
            )
            .model_dump_json()
            .encode()
        )
        await self.listeners[REPLY_TOPIC](reply)


def _set(monkeypatch: pytest.MonkeyPatch) -> list[_Bus]:
    buses: list[_Bus] = []

    def opener(**_kwargs: Any) -> _Bus:
        buses.append(_Bus())
        return buses[-1]

    monkeypatch.setattr(runtime_overlay_setting_set, "open_lane_bus", opener)
    request = ModelOverlaySettingSetRequest(
        overlay_id=OVERLAY_ID, key=KEY, value=BOOT_SET, actor=ACTOR
    )
    overlay = ModelOverlayStoreLoadOverlay(bus="kafka", bus_lane="dev", loaded_by="t")
    asyncio.run(runtime_overlay_setting_set._run(request, overlay, None, 0.01))
    return buses


def test_the_reply_is_read_with_no_consumer_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buses = _set(monkeypatch)
    assert [t for b in buses for t in b.ungrouped] == [REPLY_TOPIC]
    assert not [g for b in buses for t, g in b.grouped if t == REPLY_TOPIC]


def test_the_live_read_still_subscribes_positive_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    buses = _set(monkeypatch)
    assert [t for b in buses for t, _ in b.grouped]
