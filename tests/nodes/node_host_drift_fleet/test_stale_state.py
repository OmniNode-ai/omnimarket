# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A converged host stops reading as drifted; a failed read is not served as current."""

import asyncio
import json
import time
from collections.abc import Callable
from datetime import timedelta
from typing import cast

import pytest
from omnibase_infra.event_bus.models.model_event_headers import ModelEventHeaders
from omnibase_infra.event_bus.models.model_event_message import ModelEventMessage

from omnimarket.nodes.node_host_drift_fleet import HandlerHostDriftFleet
from omnimarket.nodes.node_host_drift_fleet.handlers.fold_host_drift_view import (
    fold_view,
)
from omnimarket.nodes.node_host_drift_fleet.models import (
    EnumHostDriftVerdict,
    ModelHostDriftFleetRequest,
    ModelHostDriftHeartbeatEvent,
    ModelHostDriftOpenItem,
)
from omnimarket.nodes.node_host_drift_fleet.node import load_topics
from omnimarket.nodes.node_host_drift_fleet.protocols import ProtocolHostDriftFleetBus

from .helpers import NOW, MemoryStore, heartbeat, overlay, resolved

pytestmark = pytest.mark.unit


def open_item(key: str, first_seen_offset: int) -> ModelHostDriftOpenItem:
    return ModelHostDriftOpenItem(
        key=key,
        kind="plugin",
        declared="merged",
        observed="behind",
        first_seen_at=NOW + timedelta(seconds=first_seen_offset),
        bound_seconds=60,
        verdict=EnumHostDriftVerdict.DRIFT,
    )


def test_resolution_closes_the_open_item_until_the_next_heartbeat() -> None:
    first = fold_view(
        previous=None,
        events=[heartbeat("host-a", open=(open_item("plugin:omni", -600),))],
        overlay=overlay(),
        now=NOW,
        consumer_group="g",
    )
    later = NOW + timedelta(seconds=30)
    second = fold_view(
        previous=first,
        events=[
            resolved(
                "host-a",
                key="plugin:omni",
                first_seen_at=NOW - timedelta(seconds=600),
                resolved_at=later,
            )
        ],
        overlay=overlay(),
        now=later,
        consumer_group="g",
    )
    host = next(h for h in second.hosts if h.host == "host-a")
    assert host.open == ()
    assert not any("plugin:omni" in alert for alert in second.alerts)


def test_reopened_item_survives_an_older_resolution() -> None:
    reopened = open_item("plugin:omni", 10)
    view = fold_view(
        previous=None,
        events=[
            heartbeat("host-a", open=(reopened,)),
            resolved("host-a", key="plugin:omni", resolved_at=NOW),
        ],
        overlay=overlay(),
        now=NOW,
        consumer_group="g",
    )
    host = next(h for h in view.hosts if h.host == "host-a")
    assert host.open == (reopened,)


class FailingBus:
    async def subscribe(self, *args: object, **kwargs: object) -> object:
        raise ConnectionError("broker unreachable")

    async def subscribe_ungrouped(self, *args: object, **kwargs: object) -> object:
        raise ConnectionError("broker unreachable")


async def test_failed_read_keeps_the_previous_view_and_says_so() -> None:
    earlier = fold_view(
        previous=None,
        events=[heartbeat("host-a", open=(open_item("plugin:omni", -600),))],
        overlay=overlay(),
        now=NOW,
        consumer_group="g",
    )
    store = MemoryStore(earlier)
    handler = HandlerHostDriftFleet(
        bus=cast(ProtocolHostDriftFleetBus, FailingBus()), state_store=store
    )
    result = await handler.handle(
        ModelHostDriftFleetRequest(
            host="host-a",
            previous=None,
            now=NOW + timedelta(hours=1),
            overlay=overlay(),
        )
    )
    assert not result.read_ok
    assert result.view.folded_at == earlier.folded_at
    assert result.view.status_line.startswith("host-drift: STALE")
    assert "broker unreachable" in result.view.status_line
    assert store.view == earlier
    assert store.saves == 0


class PartialFaultBus:
    """Delivers one valid heartbeat on the first topic, then fails on the second."""

    def __init__(self, before_fault: Callable[[], None]) -> None:
        self._delivered: ModelHostDriftHeartbeatEvent | None = None
        self._first_topic = load_topics()[0]
        self._before_fault = before_fault

    async def subscribe(
        self,
        topic: str,
        on_message: object,
        *,
        group_id: str,
        auto_offset_reset: str,
    ) -> object:
        if topic == self._first_topic:
            # A slow machine: this subscription alone outlasts the 16 ms read window.
            time.sleep(0.05)
            beat = heartbeat("host-b", checked_at=NOW + timedelta(seconds=5))
            self._delivered = beat
            await on_message(
                ModelEventMessage(
                    topic=topic,
                    value=json.dumps(
                        {"payload": beat.model_dump(mode="json")}
                    ).encode(),
                    headers=ModelEventHeaders(
                        source="test", event_type="test", timestamp=NOW
                    ),
                )
            )

            async def stop() -> None: ...

            return stop
        self._before_fault()
        raise ConnectionError("broker unreachable")

    async def subscribe_ungrouped(self, *args: object, **kwargs: object) -> object:
        raise ConnectionError("broker unreachable")


async def test_partial_failed_read_keeps_the_folded_view_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earlier = fold_view(
        previous=None,
        events=[heartbeat("host-a")],
        overlay=overlay(),
        now=NOW,
        consumer_group="g",
    )
    store = MemoryStore(earlier)
    # Both bounds of the read window stand still, so only the planted error can end the read, however slow the
    # machine. The loop's clock runs again from the fault on, so a handler that swallowed it cannot wait forever.
    loop = asyncio.get_running_loop()
    frozen = loop.time()
    monkeypatch.setattr(loop, "time", lambda: frozen)
    bus = PartialFaultBus(before_fault=monkeypatch.undo)
    handler = HandlerHostDriftFleet(
        bus=cast(ProtocolHostDriftFleetBus, bus),
        clock=lambda: NOW,
        state_store=store,
    )
    result = await handler.handle(
        ModelHostDriftFleetRequest(
            host="host-a",
            previous=None,
            now=NOW + timedelta(hours=1),
            overlay=overlay(),
        )
    )
    assert not result.read_ok
    host_b = next(h for h in result.view.hosts if h.host == "host-b")
    assert (
        host_b.last_heartbeat_at
        == heartbeat("host-b", checked_at=NOW + timedelta(seconds=5)).checked_at
    )
    assert store.view == result.view
    assert store.saves == 1
    assert result.view.status_line.startswith("host-drift: PARTIAL read failed")
    assert "ConnectionError" in result.view.status_line
