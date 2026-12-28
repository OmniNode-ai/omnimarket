# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The drain store of the bus profile, over every bus lane a pool host serves on (OMN-28167)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_host_drain_effect.adapters.bus_drain import (
    BusAdvertisementSource,
    BusDrainCommandPublisher,
)
from omnimarket.nodes.node_host_drain_effect.adapters.stores import BusDrainStore
from omnimarket.nodes.node_host_drain_effect.models.model_drain_lane_stores import (
    ModelDrainLaneStores,
    ModelDrainLaneStoresRequest,
)
from omnimarket.nodes.node_host_drain_effect.models.model_host_drain import (
    ModelDrainMark,
)
from omnimarket.nodes.node_host_drain_effect.protocols import ProtocolDrainStore


class EveryLaneDrainStore(BaseModel):
    """The store of every lane as one. A serve takes a mark only from its own lane's bus.

    A write goes to every lane. A read the lanes do not agree on is never a mark: ``mark_of`` reads not draining and
    ``is_draining`` raises, so the verb fails a drain or an undrain that one lane did not take and admits no start on it.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    stores: tuple[ProtocolDrainStore, ...]
    clock: Callable[[], datetime]
    durable: bool = True

    def set_draining(
        self,
        host_name: str,
        draining: bool,
        *,
        reason: str,
        at: datetime,
        until: datetime | None = None,
    ) -> None:
        for store in self.stores:
            store.set_draining(host_name, draining, reason=reason, at=at, until=until)

    def mark_of(self, host_name: str) -> ModelDrainMark | None:
        """The live mark that ends first when every lane holds one, else not draining."""
        now = self.clock()
        marks = [store.mark_of(host_name) for store in self.stores]
        live = [m for m in marks if m is not None and m.reads_draining(now)]
        if len(live) != len(marks):
            return ModelDrainMark(draining=False, until=None)
        return min(live, key=lambda m: (m.until is None, m.until or now))

    def is_draining(self, host_name: str) -> bool:
        readings = {store.is_draining(host_name) for store in self.stores}
        if len(readings) != 1:
            raise OSError(
                f"the bus lanes do not agree on the drain mark of {host_name}"
            )
        return readings.pop()

    def until_of(self, host_name: str) -> datetime | None:
        mark = self.mark_of(host_name)
        return mark.until if mark is not None and mark.draining else None

    def draining_hosts(self) -> tuple[str, ...]:
        """Every host any lane reads as draining."""
        hosts = {h for store in self.stores for h in store.draining_hosts()}
        return tuple(sorted(hosts))


class HandlerDrainLaneStores:
    """One bus store per lane; with no further lane, the single bus store unchanged."""

    def handle(self, request: ModelDrainLaneStoresRequest) -> ModelDrainLaneStores:
        settings = request.overlay.bus
        if settings is None:
            raise ValueError("the bus profile declares no bus block")
        # Every lane is opened before any write: a lane that cannot be reached leaves no mark anywhere.
        buses = [request.bus]
        for lane in settings.also_lanes:
            block = settings.model_copy(
                update={"lane": lane, "kafka_bootstrap": None, "also_lanes": ()}
            )
            overlay = request.overlay.model_copy(update={"bus": block})
            buses.append(request.open_bus(overlay, request.environ))
        sources = [
            BusAdvertisementSource(
                bus,
                window_seconds=settings.window_seconds,
                cache_seconds=settings.cache_seconds,
            )
            for bus in buses
        ]
        stores = tuple(
            BusDrainStore(
                BusDrainCommandPublisher(bus, source), source, clock=request.clock
            )
            for bus, source in zip(buses, sources, strict=True)
        )
        return ModelDrainLaneStores(
            store=(
                EveryLaneDrainStore(stores=stores, clock=request.clock)
                if settings.also_lanes
                else stores[0]
            ),
            source=sources[0],
        )
