# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus-backed ring receipt source: what the ring host published about each digest (OMN-27316).

One instance listens on the receipt topic for one window and keeps the receipts it read. A broker that cannot be
reached raises, so the reader holds its snapshot (a receipt that cannot be read is no receipt).
"""

from __future__ import annotations

import asyncio
import inspect
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, cast

from pydantic import ValidationError

from omnimarket.models.overlay_store.model_overlay_ring_receipt import (
    ModelOverlayRingReceipt,
)

OpenBus = Callable[[], Any]


class BusRingReceipts:
    """Reads the ring receipt topic. ``passed`` is true only for a passing receipt of that digest by the ring host."""

    def __init__(
        self,
        *,
        open_bus: OpenBus,
        topic: str,
        group_prefix: str,
        window_s: float,
        ring_hosts: Mapping[str, str],
    ) -> None:
        self._open_bus = open_bus
        self._topic = topic
        self._group_prefix = group_prefix
        self._window_s = window_s
        self._ring_hosts = ring_hosts
        self._heard: list[ModelOverlayRingReceipt] | None = None
        self.malformed = 0

    async def _listen(self) -> list[ModelOverlayRingReceipt]:
        heard: list[ModelOverlayRingReceipt] = []

        async def on_message(message: Any) -> None:
            try:
                heard.append(
                    ModelOverlayRingReceipt.model_validate_json(bytes(message.value))
                )
            except (ValidationError, ValueError, TypeError):
                self.malformed += 1

        async with self._open_bus() as bus:
            subscribe = cast("Callable[..., Awaitable[Any]]", bus.subscribe)
            extra = (
                {"auto_offset_reset": "earliest"}
                if "auto_offset_reset" in inspect.signature(bus.subscribe).parameters
                else {}
            )
            stop = await subscribe(
                self._topic,
                on_message=on_message,
                group_id=f"{self._group_prefix}.{uuid.uuid4().hex}",
                **extra,
            )
            try:
                await asyncio.sleep(self._window_s)
            finally:
                await stop()
        return heard

    async def _receipts(self) -> list[ModelOverlayRingReceipt]:
        if self._heard is None:
            self._heard = await self._listen()
        return self._heard

    async def passed(self, overlay_id: str, digest: str) -> bool:
        ring = self._ring_hosts.get(overlay_id)
        return any(
            r.passed
            and r.overlay_id == overlay_id
            and r.digest == digest
            and r.ring_host == ring
            for r in await self._receipts()
        )

    async def recorded(self, overlay_id: str, digest: str) -> bool:
        """True when the ring host already published a receipt or a refusal for this digest."""
        return any(
            r.overlay_id == overlay_id and r.digest == digest
            for r in await self._receipts()
        )


__all__ = ["BusRingReceipts"]
