# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tenant registry projection: onex.tenant.events -> tenant_registry_mirror (OMN-16930).

The relation this writes is the resolution authority for migration-time
identity conversion. ``0032_delegation_events_tenant_id_uuid_via_registry.sql``
JOINs it in its ``ALTER COLUMN ... TYPE UUID USING`` clause instead of inlining
a literal ``CASE``; a slug the mirror cannot resolve aborts that migration and
says, in the abort message, that THIS projection has not caught up.

That gives the writer here an unusual property worth stating plainly: a row
this projection declines to write does not fail here, it fails on some later
deploy, in a different repo, with the cause days upstream. Every branch below
therefore raises rather than logging-and-continuing. There is no
"skip the malformed one and keep going" path.

Only the runtime touches the database (``feedback_only_runtime_touches_database``).
``onex-api`` owns the registry and publishes it; it never writes
``omnidash_analytics``. This node never reads ``omninode_cloud``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from omnimarket.handlers.delivery_cache import load_contract
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta
from omnimarket.projection.tenant_registry_events import (
    TENANT_REGISTRY_OPERATIONS,
    ModelTenantRegistryEvent,
    TenantRegistryEventError,
)

logger = logging.getLogger(__name__)

KNOWN_PROJECTION_TABLES: frozenset[str] = frozenset({"tenant_registry_mirror"})


class TenantIdentityRebindingError(ValueError):
    """Raised when an event rebinds a known slug to a DIFFERENT tenant UUID.

    Silently accepting a rebinding would retroactively change the identity
    every past conversion resolved through this slug -- reassigning one
    customer's historical rows to another tenant. That is the exact class of
    defect OMN-15683 exists to close, so it is refused here rather than
    upserted. A legitimate re-key is an operator action with its own ticket,
    not a stream event.
    """


class HandlerTenantRegistryProjectionRunner(BaseProjectionRunner):
    """Projects tenant lifecycle events into ``tenant_registry_mirror``."""

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        _path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        self._contract: dict[str, Any] = load_contract(_path)

        _tables = self._contract.get("db_io", {}).get("db_tables", [])
        _by_role = {t["role"]: t["name"] for t in _tables}

        for role, name in _by_role.items():
            if name not in KNOWN_PROJECTION_TABLES:
                raise ValueError(
                    f"Unknown table role {role!r} maps to {name!r} which is not "
                    "in KNOWN_PROJECTION_TABLES"
                )

        if "registry_mirror" not in _by_role:
            raise ValueError("Contract missing required table role 'registry_mirror'")

        self._table_mirror: str = _by_role["registry_mirror"]

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("subscribe_topics", []))

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """RuntimeLocal def-B handler entrypoint (OMN-14355 canonical shape).

        ``request`` is the magic single-positional-param name the shared
        ``runtime_local_adapter`` recognizes and adapts. This handler takes a
        typed payload and returns a typed result -- it stays clear of the
        pre-def-B bus-envelope type and never returns a wrapped handler
        output (OMN-14355 C-core: no envelope reference in the handler core).
        """
        topics = self.subscribe_topics
        topic = str(request.pop("_topic", topics[0] if topics else ""))
        meta = MessageMeta(
            partition=int(request.pop("_partition", 0)),
            offset=int(request.pop("_offset", 0)),
            fallback_id=str(request.pop("_fallback_id", "")),
            topic=topic,
        )
        projected = asyncio.run(self.project_event(topic, request, meta))
        return {"projected": projected}

    async def fill_mirror_from_topic(self) -> tuple[int, list[str]]:
        """Write every tenant the topic holds and the mirror lacks.

        The writer's group resumes from its committed offset, so a mirror that
        was rebuilt or left short is never refilled by delivery alone. The
        topic is compacted and keyed by tenant slug, so it holds every tenant.

        A slug the mirror already holds under the same id is left alone. Every
        other record goes through :meth:`project_event`, so a slug held under
        another id is refused there, as it is on delivery. A refused record
        does not stop the rest.

        Returns the number of tenants written and the reason for each record
        refused.
        """
        self._standalone_db_tables = tuple(self._contract["db_io"]["db_tables"])
        await self._connect_standalone_databases()
        try:
            held = {
                str(row["tenant_slug"]): str(row["tenant_uuid"])
                for row in await self.db.execute(
                    f"SELECT tenant_slug, tenant_uuid FROM {self._table_mirror}"
                )
            }
            filled: set[str] = set()
            refused: list[str] = []
            topic = self.subscribe_topics[0]
            consumer = self.build_earliest_reader(topic)
            await consumer.start()
            try:
                partitions = {tp.partition: tp for tp in consumer.assignment()}
                if not partitions:
                    raise RuntimeError(f"topic {topic} has no readable partition")
                await consumer.seek_to_beginning(*partitions.values())
                ends = await consumer.end_offsets(list(partitions.values()))
                pending = {tp for tp in ends if await consumer.position(tp) < ends[tp]}
                while pending:
                    record = await consumer.getone(*pending)
                    tp = partitions[record.partition]
                    if await consumer.position(tp) >= ends[tp]:
                        pending.discard(tp)
                    if record.value is None:
                        continue
                    meta = MessageMeta(
                        topic=topic,
                        partition=record.partition,
                        offset=record.offset,
                        fallback_id="",
                    )
                    try:
                        data = json.loads(record.value)
                        if data.get("operation") not in TENANT_REGISTRY_OPERATIONS:
                            continue
                        tenant = ModelTenantRegistryEvent.from_envelope(data).tenant
                        if held.get(tenant.tenant_slug) == str(tenant.tenant_id):
                            continue
                        await self.project_event(topic, data, meta)
                    except (
                        json.JSONDecodeError,
                        TenantIdentityRebindingError,
                        TenantRegistryEventError,
                    ) as exc:
                        refused.append(str(exc))
                        logger.error(
                            "tenant_registry_mirror fill refused %s[%d]@%d: %s",
                            topic,
                            record.partition,
                            record.offset,
                            exc,
                        )
                        continue
                    filled.add(tenant.tenant_slug)
            finally:
                await consumer.stop()
        finally:
            await self.close_runtime_resources()
        logger.info(
            "tenant_registry_mirror: filled %d tenant(s) at start, refused %d record(s)",
            len(filled),
            len(refused),
        )
        return len(filled), refused

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        del topic  # single-topic node; routing is by operation, not by topic

        # OMN-17478: BaseProjectionRunner delivers the UNWRAPPED payload —
        # unwrap_envelope() strips the ModelOnexEnvelope wrapper and returns
        # payload's contents with the full transport envelope attached under
        # "_envelope". This node routes on the envelope's top-level
        # `operation` and parses `payload.tenant`, both of which live on the
        # envelope, so restore it when the runner has unwrapped. Without this,
        # every builder-emitted TENANT_CREATED read as "no operation" and was
        # silently declined at DEBUG while the offset committed — the mirror
        # could never populate from the live wire (observed on onex-dev
        # 2026-09-01: group committed past offsets 27-30, n_tup_ins=0).
        # A raw envelope (no "_envelope" key) still passes through unchanged.
        restored = data.get("_envelope")
        if isinstance(restored, dict):
            data = restored

        operation = data.get("operation")
        if (
            not isinstance(operation, str)
            or operation not in TENANT_REGISTRY_OPERATIONS
        ):
            # Not a registry mutation. onex.tenant.events is a shared
            # control-plane topic; declining an operation this node does not
            # own is correct, and is NOT the same as declining a malformed
            # registry event (which raises, below).
            logger.debug(
                "tenant lifecycle operation %r is not a registry mutation; ignoring",
                operation,
            )
            return True

        # Raises TenantRegistryEventError on anything shaped like a registry
        # mutation that cannot yield an identity. Deliberately not caught:
        # a dropped identity surfaces days later as an aborted migration.
        event = ModelTenantRegistryEvent.from_envelope(data)
        tenant = event.tenant

        # Refuse a rebinding BEFORE the upsert, so a refused write leaves zero
        # rows changed rather than a half-applied identity.
        existing = await self.db.execute(
            f"SELECT tenant_uuid FROM {self._table_mirror} WHERE tenant_slug = $1",
            tenant.tenant_slug,
        )
        if existing and str(existing[0]["tenant_uuid"]) != str(tenant.tenant_id):
            raise TenantIdentityRebindingError(
                f"tenant slug {tenant.tenant_slug!r} is already mirrored as "
                f"{existing[0]['tenant_uuid']} and this {event.operation} event "
                f"binds it to {tenant.tenant_id}. Refusing to rebind: every "
                "identity conversion that has already resolved through this "
                "slug would retroactively point at a different tenant. A "
                "legitimate re-key is an operator action with its own ticket, "
                "not a stream event (OMN-16930)."
            )

        rows = await self.db.execute(
            f"""
            INSERT INTO {self._table_mirror} (
              tenant_slug, tenant_uuid, display_name, status,
              registry_created_at, observed_at, source_event_id
            ) VALUES (
              $1, $2, $3, $4, $5, NOW(), $6
            )
            ON CONFLICT (tenant_slug) DO UPDATE SET
              display_name = EXCLUDED.display_name,
              status = EXCLUDED.status,
              registry_created_at = COALESCE(
                {self._table_mirror}.registry_created_at,
                EXCLUDED.registry_created_at
              ),
              observed_at = NOW(),
              source_event_id = EXCLUDED.source_event_id
            RETURNING tenant_slug, tenant_uuid, status, observed_at
            """,
            tenant.tenant_slug,
            str(tenant.tenant_id),
            tenant.name,
            tenant.status,
            tenant.created_at,
            str(data.get("correlation_id") or meta.fallback_id) or None,
        )

        if not rows:
            # An upsert that returns no row means the write did not land.
            # Reporting success here would let the consumer commit the offset
            # and lose the tenant permanently.
            raise RuntimeError(
                f"tenant_registry_mirror upsert for slug "
                f"{tenant.tenant_slug!r} returned no row -- refusing to report "
                "the event as projected (the offset would be committed and the "
                "tenant lost from the mirror)"
            )

        logger.info(
            "tenant_registry_mirror: %s -> %s (status=%s)",
            tenant.tenant_slug,
            tenant.tenant_id,
            tenant.status,
        )
        return True


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    runner = HandlerTenantRegistryProjectionRunner()
    asyncio.run(runner.run())
