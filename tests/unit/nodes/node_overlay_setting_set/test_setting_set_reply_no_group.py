# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The set command reads the store's reply without joining a consumer group (OMN-27461).

One consumer group per set left thousands of Empty groups on the dev broker, and the broker then had no partitions to
give other projections. The reply listener now reads the reply topic with ``subscribe_ungrouped`` (the pattern of
OMN-21818), so a set leaves no group on the reply topic. The fake broker below records every group a
``subscribe(..., group_id=...)`` would create; ``subscribe_ungrouped`` creates none.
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


class _Broker:
    """The consumer groups the broker holds, as (topic, group_id) pairs."""

    def __init__(self) -> None:
        self.groups: set[tuple[str, str]] = set()
        self.listeners: dict[str, Callable[[Any], Any]] = {}


class _Bus:
    def __init__(self, broker: _Broker) -> None:
        self._broker = broker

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
        self._broker.groups.add((topic, group_id))

        class _Message:
            value = json.dumps(live_record(loaded_at=datetime.now(UTC))).encode()

        if topic == REPLY_TOPIC:
            self._broker.listeners[topic] = on_message
        else:
            await on_message(_Message())

        async def stop() -> None:
            return None

        return stop

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Any]
    ) -> Callable[[], Any]:
        self._broker.listeners[topic] = on_message

        async def stop() -> None:
            return None

        return stop

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        class _Reply:
            value: bytes

        write = json.loads(value)
        reply = _Reply()
        reply.value = (
            ModelOverlayWriteReply(
                write_id=write["write_id"],
                overlay_id=write["overlay_id"],
                outcome=EnumOverlayWriteOutcome.COMMITTED,
                revision=1,
            )
            .model_dump_json()
            .encode()
        )
        await self._broker.listeners[REPLY_TOPIC](reply)


def _set_once(monkeypatch: pytest.MonkeyPatch, broker: _Broker) -> None:
    monkeypatch.setattr(
        runtime_overlay_setting_set, "open_lane_bus", lambda **_kw: _Bus(broker)
    )
    request = ModelOverlaySettingSetRequest(
        overlay_id=OVERLAY_ID, key=KEY, value=BOOT_SET, actor=ACTOR
    )
    overlay = ModelOverlayStoreLoadOverlay(bus="kafka", bus_lane="dev", loaded_by="t")
    asyncio.run(runtime_overlay_setting_set._run(request, overlay, None, 0.01))


def _reply_groups(broker: _Broker) -> set[tuple[str, str]]:
    return {g for g in broker.groups if g[0] == REPLY_TOPIC}


def test_overlay_setting_reply_joins_no_group(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _Broker()
    _set_once(monkeypatch, broker)
    # Positive control: the reply was heard (the set completed), through a listener that holds no group.
    assert REPLY_TOPIC in broker.listeners
    assert _reply_groups(broker) == set()


def test_overlay_setting_reads_add_no_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _Broker()
    _set_once(monkeypatch, broker)
    before = len(_reply_groups(broker))
    for _ in range(50):
        _set_once(monkeypatch, broker)
    assert len(_reply_groups(broker)) == before == 0
