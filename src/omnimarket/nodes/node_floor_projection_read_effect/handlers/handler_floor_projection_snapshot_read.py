# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one projection's snapshot topic: one publication the runtime delivers, or the topic by position (OMN-25036).

The reader pass replays each snapshot topic from a host's login, which the runtime does not hold. For the projection
the contract subscribes to, the runtime delivers each publication itself and this handler reads it the way the pass
does: the publication must name the projection the overlay names for that topic, and it keeps the time its producer
stood by it. A publication that names another projection reads ``unread`` with the reason, never as data.

``publications`` is the snapshot source of the reader pass (OMN-23391). A snapshot topic may keep every publication for
its whole retention, so a read from its start costs what the topic has kept. A publication older than the projection's
bound reads unknown on the floor, so the read starts that far back. A change whose full copy is older than the bound
cannot be read from that tail, and then the whole topic is read.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import Any, cast

import yaml

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.handlers.floor_projection import (
    BusPositionSnapshotSource,
    EnvelopeAssembler,
    ProtocolTopicEndReader,
    fold_publications,
)
from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEntry,
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionReadOverlay,
)
from omnimarket.models.model_bus_record import ModelBusRecord

NODE = "node_floor_projection_read_effect"


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


class _FromTime:
    """The same reader with a later start: what ``read_to_end`` gives is what was written from ``since`` on."""

    def __init__(self, reader: Any, since: datetime) -> None:
        self._reader = reader
        self._since = since

    async def read_to_end(self, topic: str) -> Sequence[ModelBusRecord]:
        return cast(
            "Sequence[ModelBusRecord]",
            await self._reader.read_since(topic, self._since),
        )


class HandlerFloorProjectionSnapshotRead:
    """One delivered publication, read against the overlay's bound for its topic."""

    def __init__(
        self,
        overlay: ModelFloorProjectionReadOverlay | None = None,
        environ: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._overlay = overlay
        self._environ: Mapping[str, str] = (
            environ if environ is not None else os.environ
        )
        self._clock = clock or (lambda: datetime.now(UTC))
        # Holds the parts of a publication between deliveries; made on the first one.
        self._assembler: EnvelopeAssembler | None = None

    def _read_overlay(self) -> ModelFloorProjectionReadOverlay:
        if self._overlay is None:
            spec = _contract()["runtime"]["overlay"]
            self._overlay = load_structured_overlay(
                spec["overlay_id"],
                ModelFloorProjectionReadOverlay,
                self._environ,
                file_env=spec["file_env"],
            )
        return self._overlay

    def handle(
        self, request: ModelFloorProjectionEnvelope
    ) -> ModelFloorProjectionEntry:
        topic = _contract()["runtime"]["integration_snapshot_topic"]
        overlay = self._read_overlay()
        (projection_id, spec) = next(
            (pid, s) for pid, s in overlay.projections.items() if s.topic == topic
        )
        read_at = self._clock()
        if request.projection_id != projection_id:
            return ModelFloorProjectionEntry(
                projection_id=projection_id,
                status="unread",
                max_age_s=spec.max_age_s,
                read_at=read_at,
                reason=f"{topic} holds a publication of {request.projection_id}, not of {projection_id}",
            )
        if self._assembler is None:
            self._assembler = EnvelopeAssembler()
        whole, incomplete = self._assembler.add(request)
        if whole is None:
            return ModelFloorProjectionEntry(
                projection_id=projection_id,
                status="unread",
                max_age_s=spec.max_age_s,
                read_at=read_at,
                reason=f"{topic}: {incomplete}",
            )
        return ModelFloorProjectionEntry(
            projection_id=projection_id,
            status="read",
            max_age_s=spec.max_age_s,
            read_at=read_at,
            as_of=whole.as_of,
            producer=whole.producer,
            payload=whole.payload,
        )

    async def publications(self, topic: str) -> Sequence[bytes]:
        """What a topic the overlay names holds inside its projection's bound, latest per key, oldest first."""
        overlay = self._read_overlay()
        # The in-memory bus is the default and holds no publication.
        if overlay.bus == "inmemory":
            return ()
        projection_id, spec = next(
            (pid, s) for pid, s in overlay.projections.items() if s.topic == topic
        )
        since = self._clock() - timedelta(seconds=spec.max_age_s)
        tail = await self._by_position(
            overlay, lambda bus: _FromTime(bind_bus_record_reader(bus), since)
        ).publications(topic)
        if not fold_publications(tail, projection_id).incomplete:
            return tail
        return await self._by_position(
            overlay,
            lambda bus: cast("ProtocolTopicEndReader", bind_bus_record_reader(bus)),
        ).publications(topic)

    def _by_position(
        self,
        overlay: ModelFloorProjectionReadOverlay,
        reader_of: Callable[[Any], ProtocolTopicEndReader],
    ) -> BusPositionSnapshotSource:
        bootstrap = overlay.kafka_bootstrap
        return BusPositionSnapshotSource(
            open_bus=lambda: open_lane_bus(
                bus="kafka",
                lane=None if bootstrap else overlay.bus_lane,
                kafka_bootstrap=bootstrap,
                root=workspace_root(self._environ),
            ),
            reader_of=reader_of,
            timeout_s=overlay.read_window_s,
        )


__all__ = ["HandlerFloorProjectionSnapshotRead"]
