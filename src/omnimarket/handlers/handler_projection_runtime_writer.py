# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Dispatch existing projection SQL and snapshots without a second consume loop."""

from __future__ import annotations

from typing import Any, ClassVar

from omnimarket.handlers.delivery_timing import log_delivery_duration
from omnimarket.handlers.runtime_delivery_host import RuntimeDeliveryHost
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
    deterministic_correlation_id,
)


class RuntimeProjectionWriter:
    """One runtime delivery, with all asynchronous resources scoped to its loop.

    Composition keeps the Kafka ``run()`` entrypoint out of handler routing.
    Each delivery uses the existing writer's ``project_event`` implementation,
    including its snapshot and DLQ paths. The existing per-table topology
    resolver opens and attests each workload binding; this matters for savings,
    whose tenant writes and registry reads cannot share one login role.

    Profile names identify subscriptions, not processes. The composing runtime
    must activate the writer profiles and supply ONEX_DATABASE_TOPOLOGY_PROFILE
    and the topology's workload bindings, just as the dedicated writers did.
    """

    onex_runtime_inprocess_dispatch = True
    runner_type: ClassVar[type[BaseProjectionRunner]]

    def __init__(self) -> None:
        self._host = RuntimeDeliveryHost(self.runner_type)

    def close(self) -> None:
        self._host.close()

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """Apply one delivery; never start a consumer or retain a pool."""
        data = dict(request)
        # The runtime's synchronous adapter is not an event payload or the
        # asynchronous writer's pool. Per-binding connections below are
        # resolved and attested by the same topology as that injected adapter.
        data.pop("_db", None)
        delivery = ModelProjectionRequest.from_injected(data).require_delivery_context()
        topic = str(delivery.topic)
        meta = MessageMeta(
            topic=topic,
            partition=delivery.partition,
            offset=delivery.offset,
            fallback_id=delivery.fallback_id
            or deterministic_correlation_id(topic, delivery.partition, delivery.offset),
        )
        payload = self.event_payload(delivery.payload)
        if self.acknowledge_before_delivery(topic, payload, meta):
            # OMN-27557: answered before the host opens a pool or a producer.
            return {"projected": True}
        with log_delivery_duration(type(self).__name__, topic):
            projected = self._host.deliver(topic, payload, meta)
        return {"projected": projected}

    def acknowledge_before_delivery(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Whether this delivery is answered here, so no pool opens for it (OMN-27557).

        False by default. A writer overrides it for a delivery it would only
        skip, so that the skip costs no connection.
        """
        return False

    def event_payload(self, data: dict[str, Any]) -> dict[str, Any]:
        """Return the payload ``project_event`` receives, unchanged by default.

        A subclass narrows the payload here rather than overriding ``handle``,
        so every writer reads the source coordinates in one place.
        """
        return data
