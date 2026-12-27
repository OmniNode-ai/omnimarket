# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish the integration projection as the ``integration`` floor projection (OMN-23899).

An effect that executes one typed command and reports: it publishes the projection it is handed, stamped with the
projection's own ``as_of`` (the time the pass stood by its readings), and decides nothing. The projection is built by
``node_integration_projection_compute``; the runtime module composes the two.
"""

from __future__ import annotations

import asyncio
import logging
from importlib import resources

import yaml
from pydantic import JsonValue

from omnimarket.handlers.floor_projection import (
    FoldedPublication,
    change_publication,
    max_record_bytes,
    split_envelope,
)
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.floor_projection import (
    ModelFloorProjectionEnvelope,
    ModelFloorProjectionPublishResult,
)
from omnimarket.models.integration_reading import ModelIntegrationPublishCommand
from omnimarket.models.model_operating_limits import ModelIntegrationPublishLimits
from omnimarket.nodes.node_floor_owner_map_publish_effect.handlers import (
    ProtocolEnvelopePublisher,
)

logger = logging.getLogger(__name__)


def _runtime_int(name: str) -> int:
    text = (
        resources.files("omnimarket.nodes.node_integration_reading_publish_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return int(yaml.safe_load(text)["runtime"][name])


async def _full_copy_interval_s() -> int | None:
    """The stored interval between full copies; None when it is not read, and the pass then sends a full copy."""
    try:
        limits = await asyncio.to_thread(
            read_limits,
            "integration_publish_limits",
            ModelIntegrationPublishLimits,
            host_files=True,
        )
    except LimitsUnreadError as exc:
        logger.warning("%s; publishing a full copy", exc)
        return None
    return limits.full_copy_interval_s


class IntegrationReadingPublishPass:
    """One publication of the projection it is handed, through the injected publisher.

    A projection over the bus's request limit goes out as parts (OMN-26167); the limit is the bus config's and the
    headroom under it is the contract's. Given what the topic holds, it sends only the changed and removed rows until
    the stored full-copy interval has passed; given nothing, or no stored interval, a full copy. A pass older than what the topic holds
    is refused and nothing is published.
    """

    def __init__(
        self,
        *,
        publisher: ProtocolEnvelopePublisher,
        producer: str,
        event_publisher: ProtocolEnvelopePublisher | None = None,
        held: FoldedPublication | None = None,
    ) -> None:
        self._held = held
        self._publisher = publisher
        self._producer = producer
        # OMN-25103: the same envelope on the pass event topic, for the projection writer.
        self._event_publisher = event_publisher

    async def handle(
        self, request: ModelIntegrationPublishCommand
    ) -> ModelFloorProjectionPublishResult:
        projection = request.projection
        payload: dict[str, JsonValue] = projection.model_dump(mode="json")
        envelope = ModelFloorProjectionEnvelope(
            projection_id=request.projection_id,
            as_of=projection.as_of,
            producer=self._producer,
            payload=payload,
        )
        newest = None if self._held is None else self._held.envelope
        if newest is not None and envelope.as_of < newest.as_of:
            # A full copy of an older pass would replace the one the held change records follow.
            raise ValueError(
                f"the pass as of {envelope.as_of.isoformat()} is older than the publication the topic holds "
                f"as of {newest.as_of.isoformat()}; nothing is published"
            )
        max_bytes = max_record_bytes(_runtime_int("envelope_headroom_bytes"))
        interval_s = None if self._held is None else await _full_copy_interval_s()
        change = (
            None
            if self._held is None or interval_s is None
            else change_publication(
                envelope,
                self._held,
                full_copy_interval_s=interval_s,
                max_bytes=max_bytes,
            )
        )
        parts = (change,) if change else split_envelope(envelope, max_bytes)
        for part in parts:
            await self._publisher.publish(part)
        if self._event_publisher is not None:
            for part in parts:
                await self._event_publisher.publish(part)
        return ModelFloorProjectionPublishResult(
            published=True,
            projection_id=request.projection_id,
            as_of=projection.as_of,
            entries=len(projection.rows),
        )


__all__ = ["IntegrationReadingPublishPass"]
