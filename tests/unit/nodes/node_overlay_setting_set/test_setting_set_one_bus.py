# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The set command holds one lane bus at a time: the live read finishes before the write opens its bus (OMN-23563).

Run against a lane broker the command opened the write bus first and held it while the live-record read opened a
second connection, so two lane buses were open at once and the set could not reach the store. The read now closes its
bus before the write opens its own.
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


class _Probe:
    """Counts the buses open at once and records what each one carried."""

    def __init__(self, live: dict[str, Any]) -> None:
        self.live = live
        self.open_now = 0
        self.max_open = 0
        self.opened = 0
        self.published: list[str] = []
        self.listeners: dict[str, Callable[[Any], Any]] = {}
        # The first replies are conflicts: another set committed on the revision this one was built on.
        self.conflicts = 0


class _Bus:
    def __init__(self, probe: _Probe) -> None:
        self._probe = probe

    async def __aenter__(self) -> _Bus:
        self._probe.opened += 1
        self._probe.open_now += 1
        self._probe.max_open = max(self._probe.max_open, self._probe.open_now)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._probe.open_now -= 1

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Any],
        group_id: str,
        **_extra: Any,
    ) -> Callable[[], Any]:
        class _Message:
            value = json.dumps(self._probe.live).encode("utf-8")

        await on_message(_Message())

        async def stop() -> None:
            return None

        return stop

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Any]
    ) -> Callable[[], Any]:
        # The reply listener rides the bus the write is published on, and joins no consumer group (OMN-27461).
        self._probe.listeners[topic] = on_message

        async def stop() -> None:
            return None

        return stop

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        self._probe.published.append(topic)

        class _Reply:
            value: bytes

        write = json.loads(value)
        reply = _Reply()
        conflict = self._probe.conflicts > 0
        self._probe.conflicts -= int(conflict)
        reply.value = (
            ModelOverlayWriteReply(
                write_id=write["write_id"],
                overlay_id=write["overlay_id"],
                outcome=EnumOverlayWriteOutcome.CONFLICT
                if conflict
                else EnumOverlayWriteOutcome.COMMITTED,
                revision=1,
            )
            .model_dump_json()
            .encode("utf-8")
        )
        await self._probe.listeners[REPLY_TOPIC](reply)


def _run(monkeypatch: pytest.MonkeyPatch, probe: _Probe) -> None:
    monkeypatch.setattr(
        runtime_overlay_setting_set,
        "open_lane_bus",
        lambda **_kwargs: _Bus(probe),
    )
    request = ModelOverlaySettingSetRequest(
        overlay_id=OVERLAY_ID, key=KEY, value=BOOT_SET, actor=ACTOR
    )
    overlay = ModelOverlayStoreLoadOverlay(bus="kafka", bus_lane="dev", loaded_by="t")
    asyncio.run(runtime_overlay_setting_set._run(request, overlay, None, 0.01))


def _fresh_live() -> dict[str, Any]:
    return live_record(loaded_at=datetime.now(UTC))


def test_the_command_never_holds_two_lane_buses_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = _Probe(_fresh_live())
    _run(monkeypatch, probe)
    assert probe.max_open == 1


def test_the_command_still_reads_then_writes_the_record_and_waits_for_its_reply_positive_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = _Probe(_fresh_live())
    _run(monkeypatch, probe)
    # The write is the one publish (the audit row is the projection's, from the table); the bus it rides is the second
    # one opened, after the live read's own bus closed, and the reply listener shares it.
    assert len(probe.published) == 1
    assert probe.opened == 2
    assert probe.max_open == 1


def test_a_set_that_lost_its_revision_reads_again_on_the_bus_it_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process binds one lane transport: a second one is refused, so every conflict ended the set (OMN-24028).

    Measured 2026-12-22 on the lab: of ten sets of one key from four hosts at once, the four that met a conflict were told
    "a lane transport is already bound" in place of being built again on what the store then held."""
    probe = _Probe(_fresh_live())
    probe.conflicts = 2
    _run(monkeypatch, probe)
    assert len(probe.published) == 3
    assert probe.max_open == 1
    assert probe.opened == 2
