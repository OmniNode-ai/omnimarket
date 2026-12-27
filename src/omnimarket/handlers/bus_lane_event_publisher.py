# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node's publisher of one typed event over its declared bus lane (OMN-23539, OMN-20866).

Each publish opens the overlay's declared bus lane (the broker and the client transport resolve from
the workspace's lane config under the workspace root, as every deployed node's bus does), or the
plaintext lab broker the overlay names in place of a lane, sends the event's JSON on the topic under
the namespace, keyed by the event's tick or correlation id, and waits for the broker's
acknowledgement. What the bus raises reaches the caller.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from pydantic import BaseModel

from omnimarket.topic_namespace import apply_topic_namespace


class BusLaneEventPublisher:
    """One event per call over a declared bus lane or lab broker, acknowledged (OMN-23539, OMN-20866)."""

    def __init__(
        self,
        *,
        bus_lane: str | None,
        workspace_root: str | None,
        bootstrap_servers: str | None,
    ) -> None:
        self._lane = bus_lane
        self._root = workspace_root
        self._bootstrap = bootstrap_servers

    def publish(self, topic: str, event: BaseModel) -> None:
        asyncio.run(self._send(topic, event))

    def _root_path(self) -> Path | None:
        """The workspace root as given; a caller passes it already expanded."""
        return Path(self._root) if self._root else None

    async def _send(self, topic: str, event: BaseModel) -> None:
        from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

        root = self._root_path()
        async with open_lane_bus(
            bus="kafka",
            lane=self._lane,
            kafka_bootstrap=None if self._lane else self._bootstrap,
            root=root,
        ) as bus:
            await bus.publish(
                apply_topic_namespace(topic),
                _key(event),
                event.model_dump_json().encode(),
            )


def _key(event: BaseModel) -> bytes:
    payload = event.model_dump(mode="json")
    return str(payload.get("tick", payload.get("correlation_id"))).encode()


__all__: list[str] = ["BusLaneEventPublisher"]
