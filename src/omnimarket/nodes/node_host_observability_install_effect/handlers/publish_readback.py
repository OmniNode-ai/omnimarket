# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus publication of one readback: one typed event per run, on the topic the node contract declares."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from importlib import resources
from typing import Any, Protocol

import yaml

from omnimarket.models.overlay_documents.model_observability_overlay import (
    ModelObservabilityPublish,
)

TOPIC_ROLE = "observability_readback"


class ProtocolReadbackPublisher(Protocol):
    def publish(self, topic: str, key: str, payload: bytes) -> None: ...


class BusReadbackPublisher:
    """Publishes under its own loop in a worker thread, so it is safe inside a running loop and outside one."""

    def __init__(
        self,
        open_bus: Callable[[], AbstractAsyncContextManager[Any]],
        timeout_s: float,
    ) -> None:
        self._open_bus = open_bus
        self._timeout_s = timeout_s

    async def _publish(self, topic: str, key: str, payload: bytes) -> None:
        async with self._open_bus() as bus:
            await bus.publish(topic, key.encode("utf-8"), payload)

    def publish(self, topic: str, key: str, payload: bytes) -> None:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(
                asyncio.run,
                asyncio.wait_for(
                    self._publish(topic, key, payload), timeout=self._timeout_s
                ),
            ).result()


def readback_topic() -> str:
    """The topic of the readback event, read from this node's contract: no topic string lives in code."""
    package = __package__.rsplit(".", 1)[0]
    text = resources.files(package).joinpath("contract.yaml").read_text("utf-8")
    topic = (yaml.safe_load(text) or {}).get("topics", {}).get(TOPIC_ROLE)
    if not isinstance(topic, str) or not topic:
        raise ValueError(f"the contract declares no {TOPIC_ROLE} topic")
    return topic


def readback_publish_default() -> ModelObservabilityPublish:
    """The default bus parameters, read from this node's contract: the settings of a host whose overlay declares none."""
    package = __package__.rsplit(".", 1)[0]
    text = resources.files(package).joinpath("contract.yaml").read_text("utf-8")
    block = (yaml.safe_load(text) or {}).get("readback_publish")
    if not isinstance(block, dict):
        raise ValueError("the contract declares no readback_publish default")
    return ModelObservabilityPublish.model_validate(block)


def open_publisher(
    settings: ModelObservabilityPublish, environ: Mapping[str, str]
) -> ProtocolReadbackPublisher:
    """The publisher of the overlay's ``publish`` section."""
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
        workspace_root,
    )

    return BusReadbackPublisher(
        lambda: open_lane_bus(
            bus=settings.bus,
            lane=None if settings.kafka_bootstrap else settings.bus_lane,
            kafka_bootstrap=settings.kafka_bootstrap,
            root=workspace_root(environ),
        ),
        settings.timeout_s,
    )


def readback_event(
    *,
    observer: str,
    max_age_s: int,
    hosts: list[dict[str, Any]],
    failed_services: dict[str, float],
    now: datetime | None = None,
) -> bytes:
    """One readback as JSON: every lab_hosts row's state and age, the failed services per host and the oldest reading."""
    ages = [h["age_s"] for h in hosts if h["age_s"] is not None]
    document = {
        "read_at": (now or datetime.now(UTC)).isoformat(),
        "observer": observer,
        "max_reading_age_s": max_age_s,
        "covered": sum(1 for h in hosts if h["state"] == "READ"),
        "total": len(hosts),
        "oldest_age_s": max(ages) if ages else None,
        "failed_services": failed_services,
        "hosts": hosts,
    }
    return json.dumps(document, sort_keys=True).encode("utf-8")
