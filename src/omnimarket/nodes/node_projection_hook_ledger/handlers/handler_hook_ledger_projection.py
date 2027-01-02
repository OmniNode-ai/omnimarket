# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Cloud hook-event ledger projection runner (OMN-17201, leg 5).

Shape A (OMN-15905): a standalone ``BaseProjectionRunner`` Kafka consumer with
its own dedicated Deployment, NOT a contract loaded into the shared runtime
kernel. That is not a style choice -- this node's physical subscribe topics are
tenant-prefixed CLOUD WIRE topics, and the shared kernel dispatches on bare
canonical topics.

NAMING. The class is ``HandlerHookLedgerProjection``, not
``...ProjectionRunner``, even though every sibling standalone writer in this
repo carries the ``Runner`` suffix. ``Runner`` is a hardfail type-word in the
OMN-14350 non-canonical lifecycle-class ratchet; the siblings predate it and sit
in its frozen allowlist, which may only SHRINK. Adding brand-new code to that
allowlist would be using an allowlist as a fix.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_topic_transform import (
    resolve_tenant_from_wire_topic,
)

from omnimarket.nodes.node_projection_hook_ledger.models.model_hook_ledger_event import (
    HookLedgerProjectionError,
    ModelHookLedgerProjectionRequest,
    ModelHookLedgerProjectionResult,
    derive_event_sha,
    derive_hook_ledger_row,
)
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta

logger = logging.getLogger(__name__)

#: BARE table name, deliberately. The projection adapter's identifier validator
#: rejects a dotted name, so schema qualification is the runtime's job, resolved
#: from this contract's ``db_io.db_tables[0].schema``. Same split
#: ``node_projection_work_events`` uses.
TABLE = "hook_events"
SCHEMA = "public"

#: The table's own UNIQUE constraint. This string is asserted by the test suite
#: against the contract's ``idempotency.hash_fields`` so the SQL and the
#: contract cannot drift apart silently.
CONFLICT_KEY = "(tenant_id, event_sha)"

_CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contract.yaml"

#: Published only when a row actually landed -- see the contract.
APPLIED_TOPIC_KEY = "publish_topics"

_UPSERT_SQL = f"""
INSERT INTO {SCHEMA}.{TABLE} (
    tenant_id, event_sha, event_type, occurred_at, payload,
    event_id, envelope_id, correlation_id, run_id, source, batch_sha
)
VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9, $10, $11)
ON CONFLICT (tenant_id, event_sha) DO NOTHING
RETURNING tenant_id, event_sha, event_type, occurred_at, correlation_id
"""


_FIND_BY_SHA_SQL = f"""
SELECT event_sha, envelope_id FROM {SCHEMA}.{TABLE}
WHERE tenant_id = $1 AND event_sha = ANY($2::bpchar[])
"""

_FIND_BY_EVENT_ID_SQL = f"""
SELECT event_sha, envelope_id FROM {SCHEMA}.{TABLE}
WHERE tenant_id = $1 AND occurred_at BETWEEN $3 AND $4
  AND envelope_id::text = ANY($2::text[])
"""


class HandlerHookLedgerProjection(BaseProjectionRunner):
    """Projects cloud-bus omniclaude hook events into ``public.hook_events``."""

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        self._load_contract(contract_path)

    # -- contract resolution -------------------------------------------------

    def _load_contract(self, contract_path: Path | None = None) -> None:
        """Resolve everything this runner needs from its own contract.

        Split out of ``__init__`` so the contract-derived half can be exercised
        without constructing a database adapter or a Kafka client.
        """
        with open(contract_path or _CONTRACT_PATH) as fh:
            contract: dict[str, Any] = yaml.safe_load(fh)
        self._contract = contract

        self._canonical_topics: tuple[str, ...] = tuple(
            contract["event_bus"]["subscribe_topics"]
        )
        scope = contract["config"]["hook_ledger"]["cloud_wire_scope"]
        if scope.get("all_tenants") is not True:
            raise ValueError(
                "hook ledger cloud_wire_scope.all_tenants must be true: the "
                "writer covers every tenant by pattern subscription and a "
                "per-tenant list is no longer a supported scope (OMN-17427)."
            )
        self._wire_topic_pattern: str = self.build_wire_topic_pattern(
            self._canonical_topics
        )
        self._applied_topics: tuple[str, ...] = tuple(
            contract["event_bus"]["publish_topics"]
        )
        self._dlq_topics: tuple[str, ...] = tuple(contract["event_bus"]["dlq_topics"])

    @staticmethod
    def build_wire_topic_pattern(canonical_topics: Sequence[str]) -> str:
        """Anchored regex over every tenant's wire topic for the canonical classes.

        OMN-17427. The wire topic is ``tenant-<slug>.<canonical topic>``, one per
        tenant. The old scope listed slugs in the contract, so each new tenant
        was a contract change and every tenant not listed (every team but the
        one canary) had its hook topics never read. A pattern covers every
        tenant that has such a topic, now or later, and a tenant with no topic
        costs nothing -- there is no list of topics that might not exist, which
        was the crash-loop the list form had to avoid.

        The slug part is deliberately loose (it may not contain a dot, so it
        cannot swallow the canonical topic); the exact slug shape and the
        reserved-slug refusal stay with ``resolve_tenant_from_wire_topic``,
        which :meth:`in_wire_scope` applies to every delivered record.

        Fail-closed on an empty class list: a pattern over nothing would match
        nothing and read as a healthy writer with LAG 0.
        """
        topics = list(canonical_topics)
        if not topics:
            raise ValueError(
                "hook ledger contract declares no subscribe_topics: refusing "
                "to start a writer with nothing to consume."
            )
        alternatives = "|".join(re.escape(t) for t in topics)
        return rf"^tenant-[a-z0-9][a-z0-9-]*\.(?:{alternatives})$"

    def in_wire_scope(self, wire_topic: str) -> bool:
        """True when ``wire_topic`` is a tenant wire topic of a governed class.

        Resolved through ``resolve_tenant_from_wire_topic`` (OMN-15792), the
        single runtime resolver, never a private parse. A malformed or reserved
        tenant prefix is out of scope, not an error: the broker may hand this
        consumer any topic the pattern matched.
        """
        try:
            slug, canonical = resolve_tenant_from_wire_topic(wire_topic)
        except ValueError:
            return False
        return slug is not None and canonical in self._canonical_topics

    @staticmethod
    def as_gateway_record(wire_topic: str, data: dict[str, Any]) -> dict[str, Any]:
        """Adapt hook cloud sender records to the gateway envelope shape.

        Handles the flat hook events from ``node_hook_cloud_forward_effect``
        and the journal records from ``node_hook_cloud_send_effect``.
        """
        sent = data.get("_envelope")
        if not isinstance(sent, dict) or "envelope_id" in sent or "metadata" in sent:
            return data
        hook_event: dict[str, Any] = sent
        if sent.get("event_type") == "hook.event" and isinstance(
            sent.get("payload"), dict
        ):
            hook_event = sent["payload"]
        if (
            not isinstance(hook_event.get("hook_event_name"), str)
            or not isinstance(hook_event.get("lineage"), dict)
            or not isinstance(hook_event.get("payload"), dict)
        ):
            return data
        _, canonical_topic = resolve_tenant_from_wire_topic(wire_topic)
        return {
            **hook_event,
            "_envelope": {
                "envelope_id": hook_event.get("event_id"),
                "correlation_id": sent.get("correlation_id"),
                "metadata": {
                    "tags": {"event_id": derive_event_sha(canonical_topic, hook_event)}
                },
            },
        }

    # -- BaseProjectionRunner surface ----------------------------------------

    @property
    def topics(self) -> list[str]:
        """The canonical hook classes; the physical set is :attr:`topic_pattern`."""
        return list(self._canonical_topics)

    @property
    def topic_pattern(self) -> str:
        return self._wire_topic_pattern

    @property
    def poison_dlq_topics(self) -> list[str]:
        """OMN-13634: the base-class safety net routes escaped POISON here."""
        return list(self._dlq_topics)

    async def publish_dlq(self, topic: str, value: bytes) -> None:
        """Supply the runtime-owned publisher to the base-class DLQ path."""
        publish = await self.get_publish_fn()
        if publish is None:
            message = (
                "node_projection_hook_ledger: no publisher for POISON DLQ "
                f"topic {topic} -- the record cannot be quarantined"
            )
            logger.error("%s", message)
            raise RuntimeError(message)
        await publish(topic, value)

    async def _publish_applied(self, row: dict[str, Any]) -> None:
        """Assert that a durable row landed. Never called for a suppressed duplicate."""
        publish = await self.get_publish_fn()
        if publish is None:
            return
        for topic in self._applied_topics:
            await publish(
                topic,
                json.dumps(
                    {
                        "tenant_id": row["tenant_id"],
                        "event_sha": row["event_sha"],
                        "event_type": row["event_type"],
                        "correlation_id": row["correlation_id"],
                        "occurred_at": row["occurred_at"],
                        "rows_upserted": 1,
                    },
                    default=str,
                ).encode("utf-8"),
            )

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Project one cloud-bus hook record into the ledger.

        Returns ``False`` for a topic outside the declared wire set. That is a
        genuine non-event, not a failure: the base runner commits the offset so
        an unrelated record on a shared subscription never wedges the leg. A
        record that IS in scope but cannot be derived raises
        ``HookLedgerProjectionError``, which classifies as POISON and is routed
        to the DLQ with the offset committed.
        """
        return await self.project_counted(topic, data, meta) is not None

    def derive_row(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> dict[str, Any]:
        """The row this writer makes from one record; raises what it refuses."""
        return derive_hook_ledger_row(
            wire_topic=topic,
            data=self.as_gateway_record(topic, data),
            partition=meta.partition,
            offset=meta.offset,
        )

    async def project_counted(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> int | None:
        """:meth:`project_event`, returning the rows that landed.

        ``None`` is a topic outside the wire set; ``0`` a suppressed duplicate.
        """
        if not self.in_wire_scope(topic):
            logger.warning(
                "hook ledger received a record on %s, which is not in its "
                "governed tenant wire topic scope -- not projected",
                topic,
            )
            return None

        row = self.derive_row(topic, data, meta)
        rows = await self._upsert(row)
        # ON CONFLICT DO NOTHING returns zero rows for a redelivery, so zero is
        # a SUPPRESSED DUPLICATE, not a failure -- the offset is still
        # committed and no applied-event is asserted.
        if rows:
            await self._publish_applied(row)
        return rows

    async def open_for_replay(self, db_tables: Sequence[dict[str, Any]]) -> None:
        """Open the database under the caller's own table declaration.

        The login is the one the deployment topology binds to that declaration.
        Without a topology profile this refuses; it never falls back to the
        database URL this writer's own deployment is given.
        """
        if not db_tables:
            raise ValueError("a replay needs the caller's db_io.db_tables")
        self._standalone_db_tables = tuple(db_tables)
        await self._connect_standalone_databases()
        bindings = self._standalone_bindings
        assert bindings is not None
        self._db = self._db_by_binding[bindings.write_binding_for(TABLE)]

    async def find_rows(
        self,
        tenant_id: str,
        event_shas: list[str],
        envelope_ids: list[str],
        earliest: datetime,
        latest: datetime,
    ) -> list[tuple[str, str]]:
        """(event_sha, envelope_id) of the tenant's rows holding one of the
        shas, or one of the envelope ids with an ``occurred_at`` in the range."""
        # The table is tenant-scoped under row-level security: one tenant a read.
        rows = await self.db.execute(
            _FIND_BY_SHA_SQL, tenant_id, event_shas, tenant=tenant_id
        )
        rows += await self.db.execute(
            _FIND_BY_EVENT_ID_SQL,
            tenant_id,
            envelope_ids,
            earliest,
            latest,
            tenant=tenant_id,
        )
        return [(str(r["event_sha"]), str(r["envelope_id"])) for r in rows]

    async def close_after_replay(self) -> None:
        await self._stop_producer()
        await self._close_standalone_databases()

    async def _upsert(self, row: dict[str, Any]) -> int:
        """Write one row; return how many actually landed (0 for a duplicate).

        The single write seam both entrypoints go through, so the Kafka path
        and the canonical typed path cannot drift.

        tenant= is LOAD-BEARING, not decoration. public.hook_events carries
        ENABLE + FORCE ROW LEVEL SECURITY (the owning node's migration 0002)
        with a WITH CHECK predicate of
        ``tenant_id = current_setting('app.tenant_id', true)``. FORCE means the
        table owner is not exempt either, so a write on a connection that never
        set the GUC is refused -- every row, silently, forever. The adapter sets
        it with the parameterized set_config form inside the same transaction as
        the statement; SET LOCAL semantics only hold inside one. That
        migration's own header quotes the defect this avoids (OMN-15301: "the
        projection writer never sets app.tenant_id"), and OMN-15306 is the same
        no-op with autocommit dropping the GUC before the statement ran.

        It is passed NOW rather than when the migration is un-fenced, because
        the alternative is a writer that works until the day someone lifts the
        fence and then refuses every insert.
        """
        written = await self.db.execute(
            _UPSERT_SQL,
            row["tenant_id"],
            row["event_sha"],
            row["event_type"],
            row["occurred_at"],
            json.dumps(row["payload"], default=str),
            row["event_id"],
            row["envelope_id"],
            row["correlation_id"],
            row["run_id"],
            row["source"],
            row["batch_sha"],
            tenant=row["tenant_id"],
        )
        return len(written)

    def handle(
        self, request: ModelHookLedgerProjectionRequest
    ) -> ModelHookLedgerProjectionResult:
        """Canonical definition-B entrypoint: typed request in, typed result out.

        OMN-14355 requires a new node to be born canonical. The Kafka path
        (``project_event``) and this path are the SAME code -- this is a typed
        façade over it, not a second implementation, so the two cannot drift.
        """
        if not self.in_wire_scope(request.wire_topic):
            return ModelHookLedgerProjectionResult(projected=False, rows_upserted=0)

        row = derive_hook_ledger_row(
            wire_topic=request.wire_topic,
            data=self.as_gateway_record(request.wire_topic, request.record),
            partition=request.partition,
            offset=request.offset,
        )
        rows = asyncio.run(self._upsert(row))
        if rows:
            asyncio.run(self._publish_applied(row))
        return ModelHookLedgerProjectionResult(
            projected=True,
            rows_upserted=rows,
            tenant_id=row["tenant_id"],
            event_sha=row["event_sha"],
            envelope_id=row["envelope_id"],
            correlation_id=row["correlation_id"],
        )


__all__ = ["HandlerHookLedgerProjection", "HookLedgerProjectionError"]


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    asyncio.run(HandlerHookLedgerProjection().run())
