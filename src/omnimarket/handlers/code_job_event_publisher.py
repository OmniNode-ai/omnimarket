# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish a code job's events on the bus the settings store names (OMN-28279).

A host whose store holds no record has no publisher; a record that is invalid, or
a store that does not answer, raises, never a default. The record holds the
destination and the publish timeout.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayNotFoundError,
)
from omnimarket.models.model_code_job_event import ModelCodeJobPlanned

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

SETTING_ID = "node_delegated_code_edit_orchestrator_events"


class CodeJobEventSettings(BaseModel):
    """Where the code job events go. No key has a default value in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bus_lane: str | None = Field(default=None, min_length=1)
    kafka_bootstrap: str | None = Field(default=None, min_length=1)
    publish_timeout_s: float = Field(gt=0)

    @model_validator(mode="after")
    def _one_destination(self) -> CodeJobEventSettings:
        if (self.bus_lane is None) == (self.kafka_bootstrap is None):
            raise ValueError("name exactly one of bus_lane and kafka_bootstrap")
        return self


class BusCodeJobEventPublisher:
    """One publication per event, keyed by the job's correlation id.

    It runs in a worker thread under its own loop, so it is safe to call from a
    running event loop and from none. What the bus raises reaches the caller.
    """

    def __init__(
        self,
        timeout_s: float,
        open_bus: Callable[[], AbstractAsyncContextManager[Any]],
    ) -> None:
        self._timeout_s = timeout_s
        self._open_bus = open_bus

    async def _publish(self, topic: str, event: ModelCodeJobPlanned) -> None:
        async with self._open_bus() as bus:
            await bus.publish(
                topic,
                event.correlation_id.encode("utf-8"),
                event.model_dump_json().encode("utf-8"),
            )

    def publish(self, topic: str, event: ModelCodeJobPlanned) -> None:
        with ThreadPoolExecutor() as pool:  # one submission starts one thread
            pool.submit(
                asyncio.run,
                asyncio.wait_for(self._publish(topic, event), timeout=self._timeout_s),
            ).result()


class CodeJobEventsNotConfiguredError(LookupError):
    """The settings store holds no events record, so there is nowhere to publish."""


def code_job_event_publisher_from_environment(
    env: Mapping[str, str] = os.environ,
    *,
    store: ProtocolOverlayStore | None = None,
) -> BusCodeJobEventPublisher | None:
    """The publisher the store's record names, or None when it holds no record."""
    try:
        setting = load_store_setting(
            SETTING_ID,
            CodeJobEventSettings,
            env,
            store=store
            or declared_source.resolve_declared_or_lane_store(SETTING_ID, env)[0],
        )
    except NodeOverlayNotFoundError:
        return None
    return BusCodeJobEventPublisher(
        setting.publish_timeout_s,
        lambda: open_lane_bus(
            bus="kafka",
            lane=setting.bus_lane,
            kafka_bootstrap=setting.kafka_bootstrap,
            root=workspace_root(env),
        ),
    )


class StoreCodeJobEventPublisher:
    """The publisher of the node: reads the events record at each publish."""

    def publish(self, topic: str, event: ModelCodeJobPlanned) -> None:
        publisher = code_job_event_publisher_from_environment()
        if publisher is None:
            raise CodeJobEventsNotConfiguredError(SETTING_ID)
        publisher.publish(topic, event)


#: Stateless, so one instance serves every handler.
STORE_CODE_JOB_EVENTS = StoreCodeJobEventPublisher()


__all__ = [
    "STORE_CODE_JOB_EVENTS",
    "BusCodeJobEventPublisher",
    "CodeJobEventSettings",
    "CodeJobEventsNotConfiguredError",
    "StoreCodeJobEventPublisher",
    "code_job_event_publisher_from_environment",
]
