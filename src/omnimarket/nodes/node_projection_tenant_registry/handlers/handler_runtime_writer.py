# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime entrypoints of the tenant registry projection: delivery and start fill.

The writer's consumer group resumes from its committed offset, so delivery alone
never refills a mirror rebuilt or left short (OMN-17446). The contract declares
``fill_mirror_on_start``. It reads the compacted topic from its earliest offset
with no group and no commit, and writes each tenant the mirror lacks through the
same projection the deliveries use. The fill runs as a background task, so the
runtime's boot does not wait on it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from typing import Any

from omnibase_infra.runtime.auto_wiring.context import ModelAutoWiringContext
from omnibase_infra.runtime.auto_wiring.models.model_lifecycle_hook_result import (
    ModelLifecycleHookResult,
)

from omnimarket.handlers.container.container_bus_record_reader import (
    log_reader_from_environment,
)
from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.models.model_bus_record import ModelBusRecord
from omnimarket.nodes.node_projection_tenant_registry.handlers.handler_tenant_registry_projection import (
    HandlerTenantRegistryProjectionRunner,
    TenantIdentityRebindingError,
)
from omnimarket.projection.runner import MessageMeta, deterministic_correlation_id
from omnimarket.projection.tenant_registry_events import (
    TENANT_REGISTRY_OPERATIONS,
    ModelTenantRegistryEvent,
    TenantRegistryEventError,
)

logger = logging.getLogger(__name__)

_TASK_NAME = "tenant-registry-mirror-fill"
# The event loop keeps only a weak reference to a task.
_TASKS: set[asyncio.Task[None]] = set()


class TenantMirrorProjectionWriter(RuntimeProjectionWriter):
    """Apply the existing writer once for each runtime delivery."""

    runner_type = HandlerTenantRegistryProjectionRunner


class TenantMirrorMissingRowProjection(HandlerTenantRegistryProjectionRunner):
    """The writer's projection, applied only to a tenant the mirror lacks."""

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Return True when a row was written, False when the mirror holds it."""
        tenant = ModelTenantRegistryEvent.from_envelope(data).tenant
        existing = await self.db.execute(
            f"SELECT tenant_uuid FROM {self._table_mirror} WHERE tenant_slug = $1",
            tenant.tenant_slug,
        )
        if existing and str(existing[0]["tenant_uuid"]) == str(tenant.tenant_id):
            return False
        return await super().project_event(topic, data, meta)


async def _fill(
    projection: HandlerTenantRegistryProjectionRunner,
    records: Sequence[ModelBusRecord],
) -> tuple[int, int]:
    """Write what ``records`` holds and the mirror lacks; return (filled, refused).

    ``records`` is the compacted topic in offset order, and the last event of
    each slug and UUID is the one written. A slug already mirrored under another
    UUID is refused as on delivery. A refused record is logged and counted and
    does not stop the others; a database failure stops the fill.
    """
    latest: dict[tuple[str, str], tuple[dict[str, Any], MessageMeta]] = {}
    refused = 0
    for record in records:
        if not record.value:
            continue
        try:
            data = json.loads(record.value)
            if not isinstance(data, dict):
                raise TenantRegistryEventError("record is not a JSON object")
            operation = data.get("operation")
            if (
                not isinstance(operation, str)
                or operation not in TENANT_REGISTRY_OPERATIONS
            ):
                continue
            tenant = ModelTenantRegistryEvent.from_envelope(data).tenant
        except ValueError:
            logger.exception(
                "tenant_registry_mirror start fill: unreadable record at %s[%d] "
                "offset %d",
                record.topic,
                record.partition,
                record.offset,
            )
            refused += 1
            continue
        meta = MessageMeta(
            topic=record.topic,
            partition=record.partition,
            offset=record.offset,
            fallback_id=deterministic_correlation_id(
                record.topic, record.partition, record.offset
            ),
        )
        latest[(tenant.tenant_slug, str(tenant.tenant_id))] = (data, meta)

    filled = 0
    for data, meta in latest.values():
        try:
            filled += await projection.project_runtime_event(meta.topic, data, meta)
        except TenantIdentityRebindingError:
            logger.exception("tenant_registry_mirror start fill: refused")
            refused += 1
    return filled, refused


async def _fill_and_report() -> None:
    projection: HandlerTenantRegistryProjectionRunner | None = None
    try:
        projection = TenantMirrorMissingRowProjection()
        reader = log_reader_from_environment()
        records: list[ModelBusRecord] = []
        for topic in projection.subscribe_topics:
            records.extend(await reader.read_to_end(topic))
        filled, refused = await _fill(projection, records)
        logger.info(
            "tenant_registry_mirror start fill: filled=%d refused=%d", filled, refused
        )
    except Exception:
        logger.exception(
            "tenant_registry_mirror start fill failed; the mirror may lack tenants"
        )
    finally:
        if projection is not None:
            await projection.close_runtime_resources()


async def fill_mirror_on_start(
    context: ModelAutoWiringContext,
) -> ModelLifecycleHookResult:
    """Start the fill and answer the runtime at once."""
    task = asyncio.get_running_loop().create_task(_fill_and_report(), name=_TASK_NAME)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return ModelLifecycleHookResult.succeeded(
        phase=context.phase, background_workers=[_TASK_NAME]
    )
