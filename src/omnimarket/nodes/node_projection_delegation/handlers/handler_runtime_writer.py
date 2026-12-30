# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime dispatch entrypoint for the delegation projection."""

import logging
from contextvars import ContextVar
from typing import Any

from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.models.boundary_failure_terminal import (
    acknowledge_boundary_failure_terminal,
)
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    capture_request_prompt,
    discard_held_prompt,
    held_prompt_for_terminal,
    hold_tenant,
    request_tenant,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection.envelope import envelope_tenant_identity
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.snapshot_publisher import SnapshotPayloadTooLargeError

logger = logging.getLogger(__name__)

# True only while the base writer handles a terminal this runner filled in.
_FILLED: ContextVar[bool] = ContextVar("cloud_run_prompt_filled", default=False)


class _FilledTerminalRefusedError(Exception):
    """The base writer refused a terminal this runner filled; it is replayed as it came."""


class HandlerCloudRunPrompt(DelegationProjectionRunner):
    """The delegation writer, keeping a cloud run's prompt on its row (OMN-27474 AC5).

    A cloud run's canonical terminal carries no prompt and must not (MD-42); the
    prompt is only on the run's ``delegation-request.v1`` command. The request is
    held per (tenant, run) in ``cloud_run_prompt_store`` and writes no row; the
    same tenant's terminal, arriving without a prompt, reaches the unchanged base
    writer with it filled in. The base writer is a baselined file (OMN-20304).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        topics = self._contract.get("event_bus", {}).get("subscribe_topics", [])
        self._topic_delegation_request: str = next(
            (t for t in topics if "delegation-request" in t), ""
        )

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        if self._topic_delegation_request and topic == self._topic_delegation_request:
            # Acknowledged, never projected: a request-only row would read as a
            # phantom run, and False also skips the applied emit.
            raw = request_tenant(data, envelope_tenant_identity(data))
            capture_request_prompt(
                data, await hold_tenant(raw, self._resolve_write_tenant_uuid)
            )
            return False
        if topic not in {
            self._topic_delegation_completed,
            self._topic_delegation_failed,
        }:
            return await super().project_event(topic, data, meta)
        own = data.get("prompt_text")
        if isinstance(own, str) and own.strip():
            return await super().project_event(topic, data, meta)
        raw_tenant = data.get("tenant_id")
        tenant = await hold_tenant(raw_tenant, self._resolve_write_tenant_uuid)
        held = held_prompt_for_terminal(data, tenant, raw_tenant)
        if held is None:
            return await super().project_event(topic, data, meta)
        token = _FILLED.set(True)
        try:
            projected = await super().project_event(
                topic, {**data, "prompt_text": held}, meta
            )
        except _FilledTerminalRefusedError:
            projected = None
        finally:
            _FILLED.reset(token)
        if projected is None:
            # Refused before any write: the base handles the terminal exactly as
            # it came, so its dead-letter copy and reason never carry the prompt.
            return await super().project_event(topic, data, meta)
        if projected:
            # Dropped only after an applied write, so a redelivery still finds it.
            discard_held_prompt(data, tenant, raw_tenant)
        return projected

    async def publish_snapshot_delta(
        self, exposure: ProjectionTableConfig, **delta: Any
    ) -> bool:
        """An aggregate view too big for one record is logged and left out (OMN-23369).

        The same row encodes to the same size every time. Raising left the tenant
        dirty, so every view was read again once per interval, with no write. The
        other views publish, and the next write reads this one again. A per-row
        delta still raises: it is that row's only carrier.
        """
        try:
            return await super().publish_snapshot_delta(exposure, **delta)
        except SnapshotPayloadTooLargeError as err:
            if exposure not in self._aggregate_exposures:
                raise
            logger.error(
                "OMN-23369: aggregate view not published for tenant %s: %s",
                delta.get("tenant_id"),
                err,
            )
            return False

    async def _route_malformed_to_dlq(
        self, data: dict[str, Any], reason: str, meta: MessageMeta | None = None
    ) -> bool:
        # MD-42: a terminal carrying a held prompt never reaches the bus; the
        # base refuses a terminal before writing it, so it is replayed unfilled.
        if _FILLED.get():
            raise _FilledTerminalRefusedError
        return await super()._route_malformed_to_dlq(data, reason, meta)


class DelegationProjectionWriter(RuntimeProjectionWriter):
    """Apply the existing delegation writer once for each runtime delivery."""

    runner_type = HandlerCloudRunPrompt

    def acknowledge_before_delivery(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """OMN-27557: a boundary failure terminal is counted and acknowledged before any pool opens."""
        return acknowledge_boundary_failure_terminal(
            data, node="node_projection_delegation", fallback_id=meta.fallback_id
        )
