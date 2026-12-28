# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime dispatch entrypoint for the delegation projection."""

import json
import logging
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Literal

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
from omnimarket.nodes.node_projection_delegation.models.model_snapshot_publish_refusal import (
    ModelSnapshotPublishRefusal,
)
from omnimarket.nodes.node_projection_delegation.models.model_snapshot_row_bound import (
    ModelSnapshotRowBound,
)
from omnimarket.projection.envelope import envelope_tenant_identity
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.snapshot_publisher import (
    SnapshotPayloadTooLargeError,
    assert_snapshot_within_bound,
    encode_snapshot_delta,
    resolve_snapshot_max_payload_bytes,
)

logger = logging.getLogger(__name__)

# The longest observation stamp, so a row is never measured shorter than sent.
_WIDEST_STAMP = datetime.max.replace(tzinfo=UTC).isoformat()
# The producer's own refusal for size, named and not imported: a reducer imports
# no client library.
_PRODUCER_SIZE_REFUSAL = "MessageSizeTooLargeError"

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

    It also keeps each aggregate the contract lists under ``snapshot_row_bounds``
    within the producer's declared message limit, and ends a publish refused for
    size as a typed failure on the declared dead-letter topic (OMN-26623).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        topics = self._contract.get("event_bus", {}).get("subscribe_topics", [])
        self._topic_delegation_request: str = next(
            (t for t in topics if "delegation-request" in t), ""
        )
        self._snapshot_row_bounds: dict[str, ModelSnapshotRowBound] = {
            bound.topic: bound
            for bound in map(
                ModelSnapshotRowBound.model_validate,
                self._contract.get("snapshot_row_bounds", []),
            )
        }

    async def publish_snapshot_delta(
        self,
        exposure: ProjectionTableConfig,
        *,
        op: Literal["upsert", "delete"],
        row: dict[str, Any] | None,
        source_event_id: str,
        source_topic: str,
        source_partition: int,
        source_offset: int,
        tenant_id: str = "omninode",
        key: dict[str, Any] | None = None,
    ) -> bool:
        """Bound a declared aggregate row, and end a size refusal as a typed failure.

        An aggregate refused for size is refused on every try, so it is recorded
        once and returned as not published, never raised to the republish loop.
        A per-row delta still raises, to the dead-letter route of its event.
        """
        bound = self._snapshot_row_bounds.get(exposure.topic)
        if bound is not None and row is not None:
            row = self._bounded_row(
                bound,
                exposure,
                row,
                source_event_id=source_event_id,
                source_topic=source_topic,
                source_partition=source_partition,
                source_offset=source_offset,
                tenant_id=tenant_id,
            )
        try:
            return await super().publish_snapshot_delta(
                exposure,
                op=op,
                row=row,
                source_event_id=source_event_id,
                source_topic=source_topic,
                source_partition=source_partition,
                source_offset=source_offset,
                tenant_id=tenant_id,
                key=key,
            )
        except Exception as err:
            size_refused = (
                isinstance(err, SnapshotPayloadTooLargeError)
                or type(err).__name__ == _PRODUCER_SIZE_REFUSAL
            )
            if not size_refused or exposure not in self._aggregate_exposures:
                raise
            refusal = ModelSnapshotPublishRefusal(
                snapshot_topic=exposure.topic,
                tenant_id=tenant_id,
                correlation_id=source_event_id,
                reason=str(err),
            )
            await self._route_poison_to_dlq(
                source_topic,
                refusal.model_dump(mode="json"),
                err,
                MessageMeta(
                    partition=source_partition,
                    offset=source_offset,
                    fallback_id=source_event_id,
                    topic=source_topic,
                ),
            )
            return False

    def _bounded_row(
        self,
        bound: ModelSnapshotRowBound,
        exposure: ProjectionTableConfig,
        row: dict[str, Any],
        **addressing: Any,
    ) -> dict[str, Any]:
        """``row`` with as many of its newest groups as fit the declared limit.

        A group is kept or left out whole, so no kept group reads as partly
        empty. When not even the newest one fits, the row is returned as it is
        and the publish guard refuses it.
        """
        limit_bytes = resolve_snapshot_max_payload_bytes()

        def fits(candidate: dict[str, Any]) -> bool:
            message = encode_snapshot_delta(
                exposure,
                op="upsert",
                row=candidate,
                observed_at=_WIDEST_STAMP,
                **addressing,
            )
            if message is None:
                return True
            try:
                assert_snapshot_within_bound(message, limit_bytes=limit_bytes)
            except SnapshotPayloadTooLargeError:
                return False
            return True

        if fits(row):
            return row
        raw = row[bound.entries_column]
        entries = json.loads(raw) if isinstance(raw, str) else list(raw)
        groups = sorted({str(e[bound.group_field]) for e in entries}, reverse=True)
        fitting, kept, low, high = row, 0, 1, len(groups) - 1
        while low <= high:
            middle = (low + high) // 2
            newest = set(groups[:middle])
            chosen = [e for e in entries if str(e[bound.group_field]) in newest]
            candidate = {
                **row,
                bound.entries_column: chosen,
                bound.total_column: sum(int(e[bound.total_field]) for e in chosen),
            }
            if fits(candidate):
                fitting, kept, low = candidate, middle, middle + 1
            else:
                high = middle - 1
        if kept:
            logger.warning(
                "snapshot for %s keeps the newest %d of %d %s values to stay "
                "within %d bytes",
                exposure.topic,
                kept,
                len(groups),
                bound.group_field,
                limit_bytes,
            )
        return fitting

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
