# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime dispatch entrypoint for the delegation projection."""

import asyncio
import json
import logging
from contextvars import ContextVar
from typing import Any, Literal

from omnibase_infra.runtime.observability import get_projection_apply_counters

from omnimarket.handlers.handler_projection_runtime_writer import (
    RuntimeProjectionWriter,
)
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.boundary_failure_terminal import (
    acknowledge_boundary_failure_terminal,
)
from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.models.overlay_documents.model_delegation_aggregate_republish_overlay import (
    ModelDelegationAggregateRepublishOverlay,
)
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
from omnimarket.nodes.node_projection_delegation.models.model_snapshot_part_declaration import (
    ModelSnapshotPartDeclaration,
)
from omnimarket.projection.envelope import envelope_tenant_identity
from omnimarket.projection.models import ProjectionTableConfig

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

    An aggregate the contract lists under ``snapshot_parts`` goes out as one
    record per part value, so none is left out to fit the message limit. An
    aggregate unpublished for longer than the bound in the settings store is
    recorded on the runtime health page's dropped-delta entry (OMN-28726).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        topics = self._contract.get("event_bus", {}).get("subscribe_topics", [])
        self._topic_delegation_request: str = next(
            (t for t in topics if "delegation-request" in t), ""
        )
        self._snapshot_parts: dict[str, ModelSnapshotPartDeclaration] = {
            declaration.topic: declaration
            for declaration in (
                ModelSnapshotPartDeclaration.model_validate(entry)
                for entry in self._contract.get("snapshot_parts", [])
            )
        }
        # (topic, tenant) -> when its snapshot first failed to go out.
        self._unpublished_since: dict[tuple[str, str], float] = {}
        # topic -> publish passes past the bound; a health gauge, never lowered.
        self._overdue_publishes: dict[str, int] = {}
        self._unpublished_bound_s: float | None = None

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
        """Publish an aggregate in its declared parts and record whether it went out."""
        addressing: dict[str, Any] = {
            "op": op,
            "source_event_id": source_event_id,
            "source_topic": source_topic,
            "source_partition": source_partition,
            "source_offset": source_offset,
            "tenant_id": tenant_id,
            "key": key,
        }
        if exposure not in self._aggregate_exposures or row is None:
            return await super().publish_snapshot_delta(exposure, row=row, **addressing)
        published = False
        try:
            declaration = self._snapshot_parts.get(exposure.topic)
            if declaration is None:
                published = await super().publish_snapshot_delta(
                    exposure, row=row, **addressing
                )
                return published
            part_exposure = exposure.model_copy(
                update={"key_columns": (*exposure.key_columns, declaration.part_field)}
            )
            sent: list[bool] = []
            first_error: Exception | None = None
            # A part that fails must not keep the others from going out.
            for part in self._snapshot_part_rows(declaration, row):
                try:
                    sent.append(
                        await super().publish_snapshot_delta(
                            part_exposure, row=part, **addressing
                        )
                    )
                except Exception as err:
                    first_error = first_error or err
            if first_error is not None:
                raise first_error
            published = all(sent)
            return published
        finally:
            await self._record_snapshot_outcome(
                exposure.topic, tenant_id, published=published
            )

    def _snapshot_part_rows(
        self, declaration: ModelSnapshotPartDeclaration, row: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """One row per part value, in the order the view gave the entries.

        A row without the declared column raises: it must not go out as no runs.
        """
        raw = row[declaration.entries_column]
        entries = json.loads(raw) if isinstance(raw, str) else list(raw)
        groups: dict[str, list[Any]] = {}
        for entry in entries:
            groups.setdefault(str(entry[declaration.part_field]), []).append(entry)
        # A tenant with no entries still has a snapshot, under the part "-".
        return [
            {
                **row,
                declaration.entries_column: group,
                declaration.total_column: sum(
                    int(e[declaration.total_field]) for e in group
                ),
                declaration.part_field: value,
            }
            for value, group in (groups or {"-": []}).items()
        ]

    async def _record_snapshot_outcome(
        self, topic: str, tenant: str, *, published: bool
    ) -> None:
        """Name a snapshot that has not gone out for longer than its stored bound.

        The health entry names a topic while its count keeps rising, and the
        coalescer retries a failed tenant, so an unpublished one keeps rising.
        """
        if published:
            self._unpublished_since.pop((topic, tenant), None)
            return
        # The database's time, read with the rows: this reducer keeps no clock.
        read = await self.db.execute(
            "SELECT extract(epoch FROM now())::float8 AS read_at_s", tenant=tenant
        )
        read_at_s = float(read[0]["read_at_s"])
        since = self._unpublished_since.setdefault((topic, tenant), read_at_s)
        unpublished_s = read_at_s - since
        if unpublished_s < await self._stored_unpublished_bound_s():
            return
        total = self._overdue_publishes.get(topic, 0) + 1
        self._overdue_publishes[topic] = total
        get_projection_apply_counters().record_drop_total(
            f"snapshot-not-published:{topic}", topic, total
        )
        logger.error("snapshot %s unpublished for %.0f s", topic, unpublished_s)

    async def _stored_unpublished_bound_s(self) -> float:
        """The stored bound; 0.0, every failed pass counts, with none to read."""
        if self._unpublished_bound_s is None:
            try:
                overlay = await asyncio.to_thread(
                    load_store_setting,
                    "delegation_aggregate_republish",
                    ModelDelegationAggregateRepublishOverlay,
                    process_environment(),
                    default=ModelDelegationAggregateRepublishOverlay(),
                )
            except NodeOverlayError as err:
                logger.error("OMN-28726: unpublished bound unread: %s", err)
                return 0.0
            self._unpublished_bound_s = overlay.max_unpublished_seconds
        return self._unpublished_bound_s or 0.0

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
