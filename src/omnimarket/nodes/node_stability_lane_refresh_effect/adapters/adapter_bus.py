# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bus adapters of the stability lane refresh serve tick: the request reader and the event publisher.

The reader opens the overlay's declared bus lane (the broker and the client transport resolve from the
lane config under the workspace root, as every deployed node's bus does), subscribes to the request topic
the contract names under the overlay's consumer group from the earliest uncommitted record, and collects
up to the overlay's record cap of raw request strings within its read timeout; a group join slower than
the overlay's join timeout raises :class:`StabilityServeJoinTimeoutError`. The publisher sends each
answer event on its topic under the namespace, keyed by the correlation id. Neither hard-codes a broker
address, port, group or timeout: every one comes from the overlay.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_stability_lane_refresh_effect.overlay import (
    ModelStabilityServeOverlay,
)
from omnimarket.topic_namespace import apply_topic_namespace


class StabilityServeJoinTimeoutError(Exception):
    """The consumer group join took longer than the overlay's join_timeout_s: the pass ends unread."""


class BusRequestReader:
    """Reads the raw request strings of the request topic from the overlay's declared bus lane."""

    def __init__(self, serve: ModelStabilityServeOverlay) -> None:
        self._serve = serve

    def read(self, topic: str) -> list[str]:
        return asyncio.run(self._read(topic))

    async def _read(self, topic: str) -> list[str]:
        from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

        serve = self._serve
        root = Path(os.path.expanduser(os.path.expandvars(serve.workspace_root)))
        async with open_lane_bus(
            bus="kafka", lane=serve.bus_lane, kafka_bootstrap=None, root=root
        ) as bus:
            raw: list[str] = []
            done = asyncio.Event()

            async def collect(message: Any) -> None:
                if len(raw) < serve.max_records:
                    raw.append(bytes(message.value).decode())
                if len(raw) >= serve.max_records:
                    done.set()

            try:
                handle = await asyncio.wait_for(
                    bus.subscribe(
                        apply_topic_namespace(topic),
                        on_message=collect,
                        group_id=serve.consumer_group,
                        auto_offset_reset="earliest",
                    ),
                    serve.join_timeout_s,
                )
            except TimeoutError:
                raise StabilityServeJoinTimeoutError(
                    f"the consumer group {serve.consumer_group} did not join "
                    f"within {serve.join_timeout_s} s"
                ) from None
            try:
                await asyncio.wait_for(done.wait(), serve.read_timeout_s)
            except TimeoutError:
                pass
            finally:
                await handle.stop()
        return raw


class BusEventPublisher:
    """Publishes the serve tick's answer events back on the bus, keyed by the correlation id."""

    def __init__(self, serve: ModelStabilityServeOverlay) -> None:
        self._serve = serve

    def publish(self, topic: str, body_bytes: bytes, key: str | None = None) -> None:
        asyncio.run(self._send(topic, body_bytes, key))

    async def _send(self, topic: str, body_bytes: bytes, key: str | None) -> None:
        from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

        serve = self._serve
        root = Path(os.path.expanduser(os.path.expandvars(serve.workspace_root)))
        async with open_lane_bus(
            bus="kafka", lane=serve.bus_lane, kafka_bootstrap=None, root=root
        ) as bus:
            await bus.publish(
                apply_topic_namespace(topic),
                key.encode() if key is not None else None,
                body_bytes,
            )


class BusAnswerWaiter:
    """Waits a bounded time for the typed answers carrying one correlation id on the answer topics."""

    def __init__(self, serve: ModelStabilityServeOverlay) -> None:
        self._serve = serve

    def wait(
        self, topics: Sequence[str], correlation_id: str, timeout_seconds: float
    ) -> list[tuple[str, dict[str, object]]]:
        return asyncio.run(self._wait(topics, correlation_id, timeout_seconds))

    async def _wait(
        self, topics: Sequence[str], correlation_id: str, timeout_seconds: float
    ) -> list[tuple[str, dict[str, object]]]:
        from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus

        serve = self._serve
        root = Path(os.path.expanduser(os.path.expandvars(serve.workspace_root)))
        answers: list[tuple[str, dict[str, object]]] = []
        terminal = asyncio.Event()
        # The last topic of each answer chain is a terminal one; pin-accepted alone keeps waiting.
        terminal_topics = {apply_topic_namespace(topic) for topic in topics[1:]}

        def collector(topic: str) -> Any:
            async def collect(message: Any) -> None:
                try:
                    body = json.loads(bytes(message.value).decode())
                except ValueError:
                    return
                if not isinstance(body, dict):
                    return
                if body.get("correlation_id") != correlation_id:
                    return
                answers.append((topic, body))
                if apply_topic_namespace(topic) in terminal_topics:
                    terminal.set()

            return collect

        async with open_lane_bus(
            bus="kafka", lane=serve.bus_lane, kafka_bootstrap=None, root=root
        ) as bus:
            handles = []
            try:
                for topic in topics:
                    handles.append(
                        await asyncio.wait_for(
                            bus.subscribe(
                                apply_topic_namespace(topic),
                                on_message=collector(topic),
                                group_id=f"{serve.consumer_group}-request",
                                auto_offset_reset="earliest",
                            ),
                            serve.join_timeout_s,
                        )
                    )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(terminal.wait(), timeout_seconds)
            except TimeoutError:
                raise StabilityServeJoinTimeoutError(
                    f"the consumer group {serve.consumer_group}-request did not join "
                    f"within {serve.join_timeout_s} s"
                ) from None
            finally:
                for handle in handles:
                    await handle.stop()
        return answers


__all__ = [
    "BusAnswerWaiter",
    "BusEventPublisher",
    "BusRequestReader",
    "StabilityServeJoinTimeoutError",
]
