"""Tenant BYOK credential projection: Kafka -> the ref catalog AND the route.

Consumes the two events the gateway value->ref thin-publisher
(``omnimarket.projection.credential_publisher``) emits:

  * ``credential-registered`` -- INSERTs a new ref row. The event never
    carries the secret value (``ModelCredentialRegisteredEvent`` is
    ``extra="forbid"`` with no value-shaped field), so this projection never
    sees, stores, or could leak it.
  * ``credential-revoked`` -- sets ``revoked_at`` on the matching
    ``api_key_ref``. Never deletes the row (a revoked credential stays in the
    catalog for audit; "revoked" means no longer resolvable by delegation).
    Registered and revoked land on two separate Kafka topics with no
    cross-topic ordering guarantee; a revoke that arrives before its
    matching register persists a tombstone row (OMN-16324) so the later
    register cannot silently un-revoke it -- see ``_project_revoked``.

Only this projection writes ``tenant_inference_credentials`` -- the gateway
handler that publishes these events never touches the database (OMN-15800).

Two read models, one event stream (OMN-17372 blocker b3)
--------------------------------------------------------
Registering a key made it visible; it did not make it USABLE. Executing on a
customer's key requires a row in a different table --
``delegation_routing_tenant_overlay``, the only path that produces
``cost_tier="tenant_byok"`` and threads the tenant's own ``secret_ref``
(``node_delegation_routing_reducer/handlers/handler_delegation_routing.py::
_decision_from_tenant_overlay``). That table had a creating migration
(``node_delegation_routing_reducer/migrations/0001``), a ``GRANT`` to
``tenant_projection_writer``, and NO WRITER OF ANY KIND, so a customer could
register an OpenRouter key and still have no route that selects it.

This projection now derives BOTH read models from the same event, in the same
consumer -- not from a second imperative API call. That placement is the point:
a registration durable in the catalog but absent from the route is exactly the
split being closed, and deriving both from one event makes the two states
unable to disagree. Doing it here rather than in a new node also means it runs
in a process that is already deployed on onex-dev
(``deployment-omnimarket-projection-tenant-credentials-writer.yaml``, bound to
the same ``OMNIDASH_ANALYTICS_DB_URL`` the overlay resolver reads), with the
OMN-16324 cross-topic ordering problem already solved once.

Two invariants govern the overlay half, both fail-CLOSED:

  * **An undeclared provider mints no route.** The provider->backend binding
    comes from ``configs/byok_provider_backends.v1.yaml``; a provider absent
    from it is catalogued and left unrouted. It must never inherit a platform
    backend, because every platform backend carries a HOUSE ``secret_ref``
    (``llm.openrouter.api_key``) and answering a customer on a house
    credential is what OMN-17372 ruling 3 forbids.
  * **Revocation NULLs ``secret_ref``; it does not drop the row.** Dropping it
    would return the tenant to the platform default -- the house ladder --
    which is the same forbidden outcome by a different route. Keeping an
    unresolvable row keeps the tenant on their own backend with no key, which
    fails at the effect boundary instead of quietly succeeding on ours. (The
    typed customer-facing wording of that refusal is OMN-17372 acceptance 2,
    at the effect boundary, not here.)
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.events.topics import (
    DELEGATE_SKILL_COMPLETED_TOPIC_V1,
    DELEGATE_SKILL_FAILED_TOPIC_V1,
    DELEGATION_COMPLETED_TOPIC_V1,
    DELEGATION_FAILED_TOPIC_V1,
)
from omnimarket.handlers.delivery_cache import load_contract
from omnimarket.handlers.routing.byok_provider_backends import (
    BYOK_MODEL_UNRESOLVED,
)
from omnimarket.handlers.routing.registered_endpoint_backend import (
    registered_endpoint_backend,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    terminal_event_time,
)
from omnimarket.models.model_computer_providers import (
    ModelComputerProvidersLimits,
    ModelComputerProvidersReportedEvent,
)
from omnimarket.models.model_credential_models_changed import (
    SECRET_SHAPED_KEYS,
    ModelCredentialModelsChangedEvent,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.dlq import (
    correlation_id_from_payload,
    dlq_topics_from_contract,
    route_to_dlq,
)
from omnimarket.projection.envelope import envelope_event_timestamp
from omnimarket.projection.models import ProjectionTableConfig
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
)
from omnimarket.projection.tenant_isolation import (
    TenantRequiredError,
    resolve_write_tenant,
)
from omnimarket.projection.tenant_registry_resolution import (
    async_resolve_write_tenant_uuid,
    parse_tenant_uuid,
)
from omnimarket.routing.tenant_overlay_resolver import BYOK_ALL_TASK_TYPES
from omnimarket.tenant_credential_ref import is_tenant_credential_ref

from .handler_credential_route_write import (
    HandlerCredentialRouteWrite,
    registered_expected_version,
    registered_models,
)

logger = logging.getLogger(__name__)

COMPUTER_PROVIDERS_TABLE = "tenant_computer_providers"

KNOWN_PROJECTION_TABLES: frozenset[str] = frozenset(
    {
        "tenant_inference_credentials",
        "delegation_routing_tenant_overlay",
        "tenant_registry_mirror",
        COMPUTER_PROVIDERS_TABLE,
    }
)


_SUPERSEDED_LOG = (
    "credential-registered for tenant_id=%s provider=%s arrived after "
    "a newer save of the same key slot; the route stays with that save."
)

#: The full credential-state row: every catalog column, never a secret.
#: OMN-19996: last_used_at rides along so a register or revoke publishes the
#: row with the key's last-used time instead of dropping it from the served
#: snapshot; the state topic's exposure does not list it and never carries it.
_CREDENTIAL_STATE_COLUMNS = (
    "api_key_ref, tenant_id, name, provider, created_at, revoked_at, "
    "fingerprint, set_at, expires_at, bound_host, workspace_id, key_slot, "
    "member_id, winner_revision, models, version, last_used_at"
)


#: The full route row: everything a replay needs to rebuild the route. The
#: secret_ref is the key's reference, never the key.
_OVERLAY_STATE_COLUMNS = (
    "id, tenant_id, task_type, backend_id, provider, endpoint_url, model_name, "
    "secret_ref, timeout_ms, max_tokens, models, version, created_at, updated_at"
)


# OMN-28737 AC10: the list of a signed-in computer. Its statements name only
# tenant_computer_providers, so a report can never change a saved key or a route.

#: Lists of one account are stored one after the other, so the count below is
#: exact also when several new computers arrive at the same moment.
_ONE_LIST_AT_A_TIME = "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))"

#: Newer than the stored row, and only while the account shows fewer than the
#: largest number of other computers.
_STORE_LIST = f"""
    INSERT INTO {COMPUTER_PROVIDERS_TABLE} AS stored (
      tenant_id, computer_id, reported_at, computer_name, providers, signed_out_at
    )
    SELECT $1, $2, $3, $4, $5::JSONB, NULL
    WHERE (
      SELECT count(*) FROM {COMPUTER_PROVIDERS_TABLE}
      WHERE tenant_id = $1 AND computer_id <> $2
        AND signed_out_at IS NULL AND reported_at > $6
    ) < $7
    ON CONFLICT (tenant_id, computer_id) DO UPDATE SET
      reported_at = EXCLUDED.reported_at,
      computer_name = EXCLUDED.computer_name,
      providers = EXCLUDED.providers,
      signed_out_at = NULL
    WHERE stored.reported_at < EXCLUDED.reported_at
"""

#: A sign-out changes a row and never makes one. A list and a sign-out of one
#: computer have one key on the topic, so they keep their order.
_SIGN_OUT_COMPUTER = f"""
    UPDATE {COMPUTER_PROVIDERS_TABLE}
    SET reported_at = $3, signed_out_at = $3, computer_name = NULL,
        providers = '[]'::JSONB
    WHERE tenant_id = $1 AND computer_id = $2 AND reported_at < $3
"""

#: The writer has no right to delete, so an old row stays, without its names.
_EMPTY_OLD_LISTS = f"""
    UPDATE {COMPUTER_PROVIDERS_TABLE}
    SET computer_name = NULL, providers = '[]'::JSONB
    WHERE tenant_id = $1 AND reported_at < $2 AND computer_name IS NOT NULL
"""


def reported_event(data: dict[str, Any]) -> ModelComputerProvidersReportedEvent | str:
    """The event, or why it is refused. The reason names fields, never values."""
    try:
        return ModelComputerProvidersReportedEvent.model_validate(
            {k: v for k, v in data.items() if not k.startswith("_")}
        )
    except ValidationError as exc:
        fields = sorted(
            {str(e["loc"][0]) if e["loc"] else "event" for e in exc.errors()}
            & {*ModelComputerProvidersReportedEvent.model_fields, "event"}
        )
        return f"computer-providers-reported refused: {fields or ['unknown field']}"


def _not_installed_yet(exc: Exception) -> str | None:
    """What of omnibase_infra's migration is missing, by SQLSTATE; None: another error.

    A row that breaks the tenant policy has the SQLSTATE of a missing right. It is
    another error."""
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate == "42P01":
        return "the table is missing"
    if sqlstate == "42501" and str(exc).startswith("permission denied for"):
        return "the right to write it is missing"
    return None


async def store_computer_providers(
    db: AsyncpgAdapter,
    event: ModelComputerProvidersReportedEvent,
    *,
    tenant: str,
    limits: ModelComputerProvidersLimits,
) -> None:
    """Write the row, unless the stored one is as new or newer.

    A list over the largest number of computers is not stored; onex-api refuses it
    before, as far as its reading of the table is up to date.

    Without the table, or without the right to write it, the list is logged as an
    error and skipped. This consumer also stores the saved keys, and they must not
    wait for a list of names; onex sends the full list again. Every other error
    is raised.
    """
    try:
        await _write_computer_row(db, event, tenant=tenant, limits=limits)
    except Exception as exc:
        reason = _not_installed_yet(exc)
        if reason is None:
            raise
    else:
        return
    logger.error(
        "%s: %s. The list of one computer was skipped; "
        "omnibase_infra's migration and grant must be applied (OMN-28737)",
        COMPUTER_PROVIDERS_TABLE,
        reason,
    )


async def _write_computer_row(
    db: AsyncpgAdapter,
    event: ModelComputerProvidersReportedEvent,
    *,
    tenant: str,
    limits: ModelComputerProvidersLimits,
) -> None:
    key = (tenant, event.computer_id, event.reported_at)
    if event.signed_out:
        await db.execute_in_transaction([(_SIGN_OUT_COMPUTER, key)], tenant=tenant)
        return
    await db.execute_in_transaction(
        [
            (_ONE_LIST_AT_A_TIME, (f"{COMPUTER_PROVIDERS_TABLE}:{tenant}",)),
            (
                _STORE_LIST,
                (
                    *key,
                    event.computer_name,
                    json.dumps([p.model_dump(mode="json") for p in event.providers]),
                    event.reported_at - timedelta(days=limits.hidden_after_days),
                    limits.max_computers,
                ),
            ),
            (
                _EMPTY_OLD_LISTS,
                (tenant, event.reported_at - timedelta(days=limits.emptied_after_days)),
            ),
        ],
        tenant=tenant,
    )


def _decoded_state_row(row: dict[str, Any]) -> dict[str, Any]:
    """The row as published: asyncpg hands JSONB back as text, the topic a list."""
    models = row.get("models")
    if isinstance(models, str):
        return {**row, "models": json.loads(models)}
    return row


def _credential_state(route_row: dict[str, Any]) -> dict[str, Any] | None:
    """The key's catalog row the route write returned beside the route.

    ``to_jsonb`` reaches asyncpg as text; a mock database may hand back a dict
    or nothing at all, and nothing means there is no newer row to publish.
    """
    state = route_row.get("credential_state")
    if isinstance(state, str):
        state = json.loads(state)
    return state if isinstance(state, dict) else None


def _terminal_secret_refs(data: dict[str, Any]) -> list[str]:
    """The distinct key references a delegate-skill terminal names (OMN-19996).

    The top-level ``secret_ref`` first, as before, then each attempt's
    ``secret_ref`` that has the minted tenant-key shape, in order, never twice.
    A canonical delegation terminal (OMN-27474) names its attempts in
    ``escalation_history``, a delegate-skill terminal in ``attempts``; both
    are read the same way.
    """
    refs: list[str] = []
    top = data.get("secret_ref")
    if isinstance(top, str) and top:
        refs.append(top)
    for field_name in ("attempts", "escalation_history"):
        attempts = data.get(field_name)
        if not isinstance(attempts, list):
            continue
        for row in attempts:
            ref = row.get("secret_ref") if isinstance(row, dict) else None
            if (
                isinstance(ref, str)
                and is_tenant_credential_ref(ref)
                and ref not in refs
            ):
                refs.append(ref)
    return refs


def _optional_text(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_revision(value: object) -> int | None:
    """OMN-26992 AC16: a writer revision is a positive integer or absent."""
    if value is None or isinstance(value, bool):
        return None
    revision = int(str(value))
    if revision < 1:
        raise ValueError("credential winner_revision must be a positive integer")
    return revision


def _optional_timestamp(value: object) -> datetime | None:
    """``set_at`` as asyncpg binds a TIMESTAMPTZ: the event carries ISO text."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _registered_plan(data: dict[str, Any]) -> str | None:
    """The plan a credential-registered event carries in ``metadata``, if any.

    OMN-20157. ``metadata`` is a string map the publisher already puts on the
    event, so a plan needs no new wire field and an event published before plans
    existed (no key) resolves the provider's default plan.
    """
    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    plan = metadata.get("plan")
    return str(plan) if plan else None


def _registered_model(data: dict[str, Any]) -> str:
    """The model a credential-registered event carries in ``metadata``.

    OMN-20157. The intake resolves the model from the provider's own model list
    with the customer's key and records it beside the plan. An event without one
    (the list could not be read at registration, or the event predates model
    discovery) yields the unresolved marker, which the effect resolves with the
    key before the call. There is no pinned catalogue model to fall back to.
    """
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        model = metadata.get("model")
        if isinstance(model, str) and model.strip():
            return model.strip()
    return BYOK_MODEL_UNRESOLVED


class HandlerTenantCredentialsProjectionRunner(BaseProjectionRunner):
    """Projects BYOK credential-registered/-revoked events into tenant_inference_credentials."""

    def __init__(self, contract_path: Path | None = None) -> None:
        super().__init__()
        _path = contract_path or Path(__file__).parent.parent / "contract.yaml"
        self._contract: dict[str, Any] = load_contract(_path)
        # OMN-13548: a malformed inbound event goes to the contract-declared DLQ.
        self._dlq_topics: list[str] = dlq_topics_from_contract(self._contract)

        _tables = self._contract.get("db_io", {}).get("db_tables", [])
        self._standalone_db_tables = tuple(_tables)
        _by_role = {t["role"]: t["name"] for t in _tables}

        for role, name in _by_role.items():
            if name not in KNOWN_PROJECTION_TABLES:
                raise ValueError(
                    f"Unknown table role {role!r} maps to {name!r} which is not "
                    "in KNOWN_PROJECTION_TABLES"
                )

        for required_role in (
            "credentials",
            "routing_overlay",
            "tenant_registry_mirror",
        ):
            if required_role not in _by_role:
                raise ValueError(
                    f"Contract missing required table role {required_role!r}"
                )

        self._table_credentials: str = _by_role["credentials"]
        # OMN-17372: bare/unqualified on purpose. The contract declares this
        # relation's LOGICAL domain as `tenant`, but it lives physically in
        # `public` until OMN-15359 performs the governed per-family copy --
        # omnibase_infra's TENANT_TABLES_PHYSICALLY_IN_PUBLIC_UNTIL_OMN15359
        # enumerates it for exactly that reason, and its sibling
        # `delegation_events` rides the same bridge. Emitting
        # `INSERT INTO "tenant".…` here would address a schema that exists on
        # no lane.
        self._table_routing_overlay: str = _by_role["routing_overlay"]

        node_name = str(self._contract.get("name", "projection_tenant_credentials"))
        exposures = load_projection_exposures_from_contract(
            self._contract, node_name, _path
        )
        # OMN-21217: every bus-backed exposure of a table gets each row this
        # node commits to that table, so each registry's compacted state topic
        # (its reconcile source) carries the same rows its served exposure does.
        self._snapshot_exposures: tuple[ProjectionTableConfig, ...] = tuple(
            exposure for exposure in exposures if exposure.bus_backed
        )
        # A state topic is a bus-backed exposure this node also subscribes to:
        # it reads its own committed rows back, which is what lets a replay
        # rebuild the registry. Topic to table, read from the contract, never
        # named here.
        _subscribed = set(
            self._contract.get("event_bus", {}).get("subscribe_topics", [])
        )
        self._state_tables: dict[str, str] = {
            exposure.topic: exposure.table
            for exposure in self._snapshot_exposures
            if exposure.topic in _subscribed
        }
        # OMN-28770: the models-only change topic, named by the contract.
        self._models_changed_topic: str = str(
            self._contract["credential_writes"]["deployed_projection"][
                "models_changed_topic"
            ]
        )
        # OMN-19996: the delegation terminals (completed and failed) this node
        # reads for the key each run used. A topic counts only when the
        # contract both subscribes to and routes it AND the canonical topic
        # registry names it as a delegate-skill terminal, so a later, unrelated
        # subscription is never read as a terminal.
        _routed = {
            str(entry.get("topic"))
            for entry in self._contract.get("handler_routing", {}).get("handlers", [])
            if isinstance(entry, dict)
        }
        # OMN-27474: a cloud run's terminal reaches the bus on the canonical
        # delegation topics, so those count as terminals too.
        self._terminal_topics: frozenset[str] = frozenset(
            {
                DELEGATE_SKILL_COMPLETED_TOPIC_V1,
                DELEGATE_SKILL_FAILED_TOPIC_V1,
                DELEGATION_COMPLETED_TOPIC_V1,
                DELEGATION_FAILED_TOPIC_V1,
            }
            & _subscribed
            & _routed
        )

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract.get("event_bus", {}).get("subscribe_topics", []))

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        """RuntimeLocal def-B handler entrypoint. Delegates to project_event().

        ``request`` is a magic single-positional-param name the shared
        ``runtime_local_adapter`` recognizes and adapts (OMN-14355 canonical
        handler shape) -- unlike the prior ``input_data`` name, which the
        canon-shape ratchet classified as a nonadaptable, non-canonical
        signature.
        """
        topics = self.subscribe_topics
        topic = str(request.pop("_topic", topics[0] if topics else ""))
        meta = MessageMeta(
            partition=int(request.pop("_partition", 0)),
            offset=int(request.pop("_offset", 0)),
            fallback_id=str(request.pop("_fallback_id", "")),
            topic=topic,
        )
        ok = asyncio.run(self.project_event(topic, request, meta))
        return {"projected": ok}

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        subscribe = self.subscribe_topics
        topic_registered = subscribe[0] if len(subscribe) > 0 else ""
        topic_revoked = subscribe[1] if len(subscribe) > 1 else ""

        if topic == topic_registered:
            return await self._project_registered(data, meta)
        if topic == topic_revoked:
            return await self._project_revoked(data, meta)
        if topic == self._models_changed_topic and topic in subscribe:
            return await self._project_models_changed(data, meta)
        state_table = self._state_tables.get(topic)
        if state_table == self._table_credentials:
            return await self._apply_credential_state(data)
        if state_table == self._table_routing_overlay:
            return await self._apply_overlay_state(data)
        if topic in self._terminal_topics:
            return await self._project_last_used(data, meta)
        # Read last and only here, so a fault in this section stops no saved key.
        if (
            topic in subscribe
            and topic == self._contract["computer_providers"]["reported_topic"]
        ):
            return await self._project_computer_providers(data, meta)
        return False

    async def _project_computer_providers(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """OMN-28737 AC10: store the provider list a signed-in computer reported."""
        event = reported_event(data)
        if isinstance(event, str):
            # Only the names of the refused fields go on: the payload may hold
            # what may not be stored.
            return await self._route_malformed_to_dlq({}, event, meta)
        await store_computer_providers(
            self.db_for(COMPUTER_PROVIDERS_TABLE, operation="write"),
            event,
            tenant=await self._registry_tenant_uuid(event.tenant_id),
            limits=ModelComputerProvidersLimits.model_validate(
                self._contract["computer_providers"]["limits"]
            ),
        )
        return True

    async def _publish_snapshot_if_available(
        self,
        row: dict[str, Any] | None,
        meta: MessageMeta,
        data: dict[str, Any],
        *,
        table: str | None = None,
        required_column: str | None = None,
    ) -> None:
        """Best-effort snapshot publish (OMN-15800): a no-op unless this node
        declares a bus_backed exposure of ``table`` AND the write returned a
        real row. ``table`` defaults to the credential catalog.
        ``required_column`` limits the publish to exposures that list it."""
        if row is None:
            return
        table = table or self._table_credentials
        source_event_id = str(data.get("correlation_id") or meta.fallback_id)
        for exposure in self._snapshot_exposures:
            if exposure.table != table:
                continue
            if required_column is not None and required_column not in exposure.columns:
                continue
            await self.publish_snapshot_delta(
                exposure,
                op="upsert",
                row={
                    column: value
                    for column, value in _decoded_state_row(row).items()
                    if column in exposure.columns
                },
                source_event_id=source_event_id,
                source_topic=meta.topic,
                source_partition=meta.partition,
                source_offset=meta.offset,
                tenant_id=str(row["tenant_id"]),
            )

    async def _route_malformed_to_dlq(
        self, data: dict[str, Any], reason: str, meta: MessageMeta
    ) -> bool:
        """Route a malformed inbound event to the contract-declared DLQ topic.

        The payload, the reason and its correlation_id are published to the DLQ
        so the event stays recoverable on the bus; returning True commits the
        offset instead of reprocessing it in a loop (OMN-13548).
        """
        await route_to_dlq(
            publish=await self.get_publish_fn(),
            dlq_topics=self._dlq_topics,
            original_message=data,
            failure_reason=reason,
            handler="node_projection_tenant_credentials",
            correlation_id=correlation_id_from_payload(data, fallback=meta.fallback_id),
        )
        return True

    async def _project_last_used(self, data: dict[str, Any], meta: MessageMeta) -> bool:
        """Record a delegation terminal's time on the key it ran with (OMN-19996).

        The terminal's ``secret_ref`` is the key reference the run resolved;
        a run that resolved none names none and records nothing. The time is
        the one the run's delegation_events row records (``terminal_event_time``:
        the terminal's own ``emitted_at``, else its envelope time; the runtime
        kernel's ``_envelope_timestamp`` serves as the envelope time on that
        seam), never the time this consumer saw it, and an un-timed terminal
        records nothing rather than an invented time.

        One guarded UPDATE, scoped to the terminal's tenant: another tenant's
        key never changes, a ref with no catalog row (a house key, an unknown
        ref) creates nothing, and a terminal older than the stored time never
        lowers it, so terminals may arrive in any order. A revoked key still
        records use. The version is not raised: the compacted state topic does
        not carry this column, so the changed row is published only to the
        exposures that list it.

        Amendment 1: every key the run used moves, not only the top-level
        ``secret_ref``. A deployed-path run can name earlier keys on its
        attempts; each distinct minted tenant key gets the same terminal time
        through the same guarded UPDATE.
        """
        api_key_refs = _terminal_secret_refs(data)
        try:
            used_at = terminal_event_time(data) or envelope_event_timestamp(data)
        except ValidationError as exc:
            # OMN-13548: a terminal whose time is not an aware timestamp is
            # malformed; it goes to the declared DLQ rather than being dropped.
            return await self._route_malformed_to_dlq(
                data,
                f"delegation terminal time is not an aware timestamp: {exc}",
                meta,
            )
        if not api_key_refs or used_at is None:
            logger.debug(
                "delegation terminal names no secret_ref or envelope time -- "
                "no credential last-used write"
            )
            return True
        try:
            tenant = resolve_write_tenant(
                data.get("tenant_id"), table=self._table_credentials
            )
        except TenantRequiredError:
            logger.warning(
                "delegation terminal for correlation_id=%s carries no tenant_id "
                "under enforced isolation -- no credential last-used write",
                data.get("correlation_id"),
            )
            return True
        for api_key_ref in api_key_refs:
            rows = await self.db_for(
                self._table_credentials, operation="write"
            ).execute(
                f"""
                UPDATE {self._table_credentials}
                   SET last_used_at = $2
                 WHERE api_key_ref = $1
                   AND tenant_id = $3
                   AND (last_used_at IS NULL OR last_used_at < $2)
                RETURNING {_CREDENTIAL_STATE_COLUMNS}
                """,
                api_key_ref,
                used_at,
                tenant,
                tenant=tenant,
            )
            await self._publish_snapshot_if_available(
                rows[0] if rows else None, meta, data, required_column="last_used_at"
            )
        return True

    async def _apply_credential_state(self, data: dict[str, Any]) -> bool:
        """Apply one committed credential row read back from the state topic.

        OMN-21217. The row is this node's own earlier commit, so applying it is
        a no-op when the stored row is the same or newer: the upsert writes only
        when the stored version is not above the row's. A revoke is never
        undone by an older-looking row, and nothing is published again, so the
        node cannot feed itself.
        """
        if data.get("op") != "upsert":
            return True
        row = data.get("row")
        if not isinstance(row, dict):
            logger.warning("credential-state message carries no row -- skipping")
            return True
        api_key_ref = row.get("api_key_ref")
        tenant_id = row.get("tenant_id")
        version = row.get("version")
        if not api_key_ref or not tenant_id or not isinstance(version, int):
            logger.warning(
                "credential-state row missing api_key_ref/tenant_id/version -- skipping"
            )
            return True
        created_at = _optional_timestamp(row.get("created_at")) or datetime.now(UTC)
        await self.db_for(self._table_credentials, operation="write").execute(
            f"""
            INSERT INTO {self._table_credentials} (
              api_key_ref, tenant_id, name, provider, created_at, revoked_at,
              fingerprint, set_at, expires_at, bound_host, workspace_id, models,
              version, key_slot, member_id, winner_revision
            ) VALUES (
              $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::JSONB, $13,
              $14, $15, $16
            )
            ON CONFLICT (api_key_ref) DO UPDATE SET
              tenant_id = EXCLUDED.tenant_id,
              name = EXCLUDED.name,
              provider = EXCLUDED.provider,
              revoked_at = COALESCE(
                {self._table_credentials}.revoked_at, EXCLUDED.revoked_at
              ),
              fingerprint = EXCLUDED.fingerprint,
              set_at = EXCLUDED.set_at,
              expires_at = EXCLUDED.expires_at,
              bound_host = EXCLUDED.bound_host,
              workspace_id = EXCLUDED.workspace_id,
              models = EXCLUDED.models,
              version = EXCLUDED.version,
              key_slot = EXCLUDED.key_slot,
              member_id = EXCLUDED.member_id,
              winner_revision = EXCLUDED.winner_revision
            WHERE {self._table_credentials}.version <= EXCLUDED.version
            """,
            str(api_key_ref),
            str(tenant_id),
            _optional_text(row.get("name")),
            _optional_text(row.get("provider")),
            created_at,
            _optional_timestamp(row.get("revoked_at")),
            _optional_text(row.get("fingerprint")),
            _optional_timestamp(row.get("set_at")),
            _optional_timestamp(row.get("expires_at")),
            _optional_text(row.get("bound_host")),
            _optional_text(row.get("workspace_id")),
            None if row.get("models") is None else json.dumps(row["models"]),
            version,
            # OMN-26992 AC16: a rebuilt registry keeps each key's slot revision.
            _optional_text(row.get("key_slot")),
            _optional_text(row.get("member_id")),
            _optional_revision(row.get("winner_revision")),
            tenant=str(tenant_id),
        )
        return True

    async def _apply_overlay_state(self, data: dict[str, Any]) -> bool:
        """Apply one committed route row read back from the overlay-state topic.

        OMN-21217, the overlay registry's twin of ``_apply_credential_state``:
        a row is applied only when the stored route's version is not above
        it, and a row that names a key never re-points the route at a key
        already revoked here. Nothing is published again.
        """
        if data.get("op") != "upsert":
            return True
        row = data.get("row")
        if not isinstance(row, dict):
            logger.warning("overlay-state message carries no row -- skipping")
            return True
        tenant_id = row.get("tenant_id")
        task_type = row.get("task_type")
        version = row.get("version")
        if (
            not tenant_id
            or not task_type
            or not row.get("backend_id")
            or not row.get("endpoint_url")
            or not row.get("model_name")
            or not isinstance(version, int)
        ):
            logger.warning(
                "overlay-state row missing tenant_id/task_type/backend/endpoint/"
                "model/version -- skipping"
            )
            return True
        secret_ref = _optional_text(row.get("secret_ref"))
        await self.db_for(self._table_routing_overlay, operation="write").execute(
            f"""
            INSERT INTO {self._table_routing_overlay} (
              tenant_id, task_type, backend_id, provider, endpoint_url, model_name,
              secret_ref, timeout_ms, max_tokens, models, version,
              created_at, updated_at
            )
            SELECT
              $1::TEXT, $2::TEXT, $3::TEXT, $4::TEXT, $5::TEXT, $6::TEXT,
              $7::TEXT, $8::INTEGER, $9::INTEGER, $10::JSONB, $11::BIGINT,
              COALESCE($12::TIMESTAMPTZ, NOW()), COALESCE($13::TIMESTAMPTZ, NOW())
            WHERE $7::TEXT IS NULL OR NOT EXISTS (
              SELECT 1 FROM {self._table_credentials}
               WHERE api_key_ref = $7::TEXT AND revoked_at IS NOT NULL
            )
            ON CONFLICT (tenant_id, task_type) DO UPDATE SET
              backend_id = EXCLUDED.backend_id,
              provider = EXCLUDED.provider,
              endpoint_url = EXCLUDED.endpoint_url,
              model_name = EXCLUDED.model_name,
              secret_ref = EXCLUDED.secret_ref,
              timeout_ms = EXCLUDED.timeout_ms,
              max_tokens = EXCLUDED.max_tokens,
              models = EXCLUDED.models,
              version = EXCLUDED.version,
              updated_at = EXCLUDED.updated_at
            WHERE {self._table_routing_overlay}.version <= EXCLUDED.version
            """,
            str(tenant_id),
            str(task_type),
            str(row["backend_id"]),
            _optional_text(row.get("provider")),
            str(row["endpoint_url"]),
            str(row["model_name"]),
            secret_ref,
            row.get("timeout_ms"),
            row.get("max_tokens"),
            json.dumps(row.get("models") or []),
            version,
            _optional_timestamp(row.get("created_at")),
            _optional_timestamp(row.get("updated_at")),
            tenant=str(tenant_id),
        )
        return True

    async def _registry_tenant_uuid(self, tenant_identity: str) -> str:
        """The tenant UUID a registration or revoke is stored under (OMN-26594).

        ``onex secret register-tenant-key --tenant <slug>`` publishes the slug,
        while the router reads the overlay and the catalog by the caller's
        tenant UUID. A slug is resolved here through ``tenant_registry_mirror``
        so both tables carry the one id form; a UUID is already that form and is
        used as given. A slug the registry does not know raises
        ``TenantRegistryResolutionError`` (the runner's POISON path) and writes
        nothing, never a row under the slug.
        """
        if parse_tenant_uuid(tenant_identity) is not None:
            return tenant_identity.strip()
        resolved = await async_resolve_write_tenant_uuid(
            self.db_for("tenant_registry_mirror", operation="read"), tenant_identity
        )
        if resolved is None:
            raise ValueError("a credential event must name its tenant")
        return resolved

    async def _project_models_changed(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Replace a saved key's models; a route on that key takes them (OMN-28770).

        One statement: the key row changes only at ``expected_version``, live,
        under its own tenant and provider, and the route update reads that
        write. ``secret_ref`` is never set, so no route moves. A second
        delivery finds the version already raised and changes nothing.
        """
        try:
            event = ModelCredentialModelsChangedEvent.model_validate(data)
        except ValueError as exc:
            # The model hides input values in its error text.
            # A secret-shaped field is never copied onto the DLQ topic.
            return await self._route_malformed_to_dlq(
                {k: v for k, v in data.items() if k not in SECRET_SHAPED_KEYS},
                f"credential-models-changed is malformed: {exc}",
                meta,
            )
        tenant_id = await self._registry_tenant_uuid(event.tenant_id)
        rows = await self.db_for(
            self._table_routing_overlay, operation="write"
        ).execute(
            f"""
            WITH chosen AS (
              UPDATE {self._table_credentials}
              SET models = $5::JSONB,
                  version = {self._table_credentials}.version + 1
              WHERE api_key_ref = $2::TEXT AND tenant_id = $1::TEXT
                AND provider = $3::TEXT AND revoked_at IS NULL
                AND version = $4::BIGINT
              RETURNING {_CREDENTIAL_STATE_COLUMNS}
            ), route AS (
              UPDATE {self._table_routing_overlay}
              SET model_name = $6::TEXT, models = $5::JSONB,
                  version = {self._table_routing_overlay}.version + 1,
                  updated_at = NOW()
              WHERE tenant_id = $1::TEXT AND secret_ref = $2::TEXT
                AND EXISTS (SELECT 1 FROM chosen)
              RETURNING {_OVERLAY_STATE_COLUMNS}
            )
            SELECT to_jsonb(chosen) AS credential_state,
                   to_jsonb(route) AS route_state
            FROM chosen LEFT JOIN route ON TRUE
            """,
            tenant_id,
            event.api_key_ref,
            event.provider,
            event.expected_version,
            json.dumps(event.models),
            event.models[0],
            tenant=tenant_id,
        )
        if not rows:
            logger.warning(
                "credential_models_change_refused tenant_id=%s expected_version=%s",
                tenant_id,
                event.expected_version,
            )
            return True
        await self._publish_snapshot_if_available(
            _credential_state(rows[0]), meta, data
        )
        for row in rows:
            route = row.get("route_state")
            if isinstance(route, str):
                route = json.loads(route)
            await self._publish_snapshot_if_available(
                route, meta, data, table=self._table_routing_overlay
            )
        return True

    async def _project_registered(
        self, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        api_key_ref = data.get("api_key_ref")
        tenant_id = data.get("tenant_id")
        provider = data.get("provider")
        name = data.get("name")
        if not api_key_ref or not tenant_id or not provider or not name:
            logger.warning(
                "credential-registered missing api_key_ref/tenant_id/provider/name "
                "-- skipping"
            )
            return True
        tenant_id = await self._registry_tenant_uuid(str(tenant_id))

        # Defense in depth: the publisher's event model is extra="forbid" with
        # no value-shaped field, so this can never legitimately be present --
        # but if a malformed/forged message ever carries one, refuse to
        # persist it rather than silently dropping just that key.
        for leak_key in ("value", "key_value", "secret", "api_key"):
            if leak_key in data:
                raise ValueError(
                    f"credential-registered payload carries a secret-shaped "
                    f"field {leak_key!r} -- refusing to project (would risk "
                    "persisting a secret value into the ref catalog)"
                )

        endpoint_metadata = data.get("metadata") or {}
        if not isinstance(endpoint_metadata, dict):
            raise ValueError("Credential metadata must be a mapping")
        registered_endpoint_backend(
            str(provider),
            plan=_registered_plan(data),
            base_url=endpoint_metadata.get("base_url"),
            connection_id=endpoint_metadata.get("connection_id"),
        )
        models = registered_models(data)
        expected_version = registered_expected_version(data)
        rows = await self.db_for(self._table_credentials, operation="write").execute(
            f"""
            INSERT INTO {self._table_credentials} (
              api_key_ref, tenant_id, name, provider, created_at,
              fingerprint, set_at, expires_at, bound_host, workspace_id,
              key_slot, member_id, winner_revision
            ) VALUES (
              $1, $2, $3, $4, NOW(), $5, $6, $7, $8, $9, $10, $11, $12
            )
            ON CONFLICT (api_key_ref) DO UPDATE SET
              tenant_id = EXCLUDED.tenant_id,
              name = EXCLUDED.name,
              provider = EXCLUDED.provider,
              fingerprint = COALESCE(EXCLUDED.fingerprint, {self._table_credentials}.fingerprint),
              set_at = COALESCE(EXCLUDED.set_at, {self._table_credentials}.set_at),
              expires_at = COALESCE(EXCLUDED.expires_at, {self._table_credentials}.expires_at),
              bound_host = COALESCE(EXCLUDED.bound_host, {self._table_credentials}.bound_host),
              workspace_id = COALESCE(EXCLUDED.workspace_id, {self._table_credentials}.workspace_id),
              key_slot = COALESCE(EXCLUDED.key_slot, {self._table_credentials}.key_slot),
              member_id = COALESCE(EXCLUDED.member_id, {self._table_credentials}.member_id),
              winner_revision = COALESCE(EXCLUDED.winner_revision, {self._table_credentials}.winner_revision),
              version = {self._table_credentials}.version + 1
            RETURNING {_CREDENTIAL_STATE_COLUMNS}
            """,
            str(api_key_ref),
            str(tenant_id),
            str(name),
            str(provider),
            # A locally set key carries both (0005); a hosted event does not,
            # and COALESCE keeps a stored value rather than erasing it.
            _optional_text(data.get("fingerprint")),
            _optional_timestamp(data.get("set_at")),
            # OMN-20991: the key's expiry, so routing can skip a lapsed key.
            _optional_timestamp(data.get("expires_at")),
            # OMN-21012: the lab host whose Claude account owns the key.
            _optional_text(data.get("bound_host")),
            # OMN-20967: the Anthropic workspace the key belongs to.
            _optional_text(data.get("workspace_id")),
            # OMN-26992 AC16: the key slot and the writer's revision for it.
            _optional_text(data.get("key_slot")),
            _optional_text(data.get("member_id")),
            _optional_revision(data.get("winner_revision")),
            # OMN-15919: bind app.tenant_id to the tenant this statement
            # actually names. The adapter previously derived the GUC on its
            # own from resolve_read_tenant(None) -- a second resolver that
            # has never seen this row -- so the RLS policy compared a value
            # this writer chose against one it did not.
            tenant=str(tenant_id),
        )
        # Strictly after the catalog write: the guard below reads the row this
        # statement just produced, so a revoke that landed first (OMN-16324's
        # tombstone) is already visible and blocks the route.
        route = await self._project_routing_overlay(
            tenant_id=str(tenant_id),
            provider=str(provider),
            api_key_ref=str(api_key_ref),
            plan=_registered_plan(data),
            model=models[0] if models else _registered_model(data),
            models=models,
            expected_version=expected_version,
            base_url=endpoint_metadata.get("base_url"),
            connection_id=endpoint_metadata.get("connection_id"),
        )
        # The route write also records the key's own model choices on its
        # catalog row (OMN-21217); that later row is the one to publish.
        chosen = _credential_state(route) if route is not None else None
        if route is not None and route.get("superseded"):
            route = None  # OMN-26992: only the key's own models were written.
        committed = chosen if chosen is not None else (rows[0] if rows else None)
        await self._publish_snapshot_if_available(committed, meta, data)
        await self._publish_snapshot_if_available(
            route, meta, data, table=self._table_routing_overlay
        )
        return True

    async def _project_routing_overlay(
        self,
        *,
        tenant_id: str,
        provider: str,
        api_key_ref: str,
        plan: str | None = None,
        model: str = BYOK_MODEL_UNRESOLVED,
        models: list[str] | None = None,
        expected_version: int | None = None,
        base_url: object = None,
        connection_id: object = None,
    ) -> dict[str, Any] | None:
        """Mint the route that actually selects this customer's key (OMN-17372).

        One row per tenant, keyed ``(tenant_id, BYOK_ALL_TASK_TYPES)``. The
        sentinel task type is what the customer's act actually means -- they
        registered a KEY, not a per-task-class routing policy -- and it keeps
        the write independent of ``task_class_contracts.v1.yaml``, which a
        row-per-task-class fan-out would have to enumerate and would silently
        strand for any class added later.

        Returns the committed route row, carrying the key's catalog row as the
        route write left it under ``credential_state``, when a route exists
        for this credential afterwards, ``None`` when none was minted.
        OMN-26992: when a newer save of the same key slot holds the route, the
        route stays as it is and only the key's own models are written; the
        result is then ``superseded`` and carries the catalog row alone.
        ``None`` is not an error: an undeclared provider is catalogued and left
        unrouted rather than inheriting a platform backend and its house
        credential.

        OMN-21217: the same statement records the chosen models on the key's
        own catalog row and raises its version, only when the route write
        applied. Routing binds a pooled key to its own choices, so a refused
        version-conflict replace leaves both the route and the key unchanged.
        """
        # OMN-20157: the plan the credential was registered under selects which
        # product endpoint the route addresses; the overlay row records it
        # through the ``backend_id`` it is minted with. No plan means the
        # provider's default plan (glm: the general API, byok-glm-general). A
        # detection-only plan (glm coding_plan) resolves to nothing here, so no
        # route to the Coding Plan endpoint is ever minted for a customer.
        backend = registered_endpoint_backend(
            provider, plan=plan, base_url=base_url, connection_id=connection_id
        )
        if backend is None:
            # Deliberately not a raise and not a DLQ: the credential itself is
            # valid and now visible to its owner. What does not exist is a
            # backend to point it at. Falling back to a platform backend here
            # is the one thing that must never happen (OMN-17372 ruling 3), so
            # the fail-closed outcome is "no row".
            logger.warning(
                "credential-registered for tenant_id=%s names provider=%r, which "
                "is not declared in the BYOK provider catalog "
                "(configs/byok_provider_backends.v1.yaml) for plan=%r, or whose "
                "plan is declared detection-only (customer_routable false: the "
                "provider's terms bar it from third-party systems, OMN-20157) -- "
                "the credential is catalogued but NO delegation route was minted "
                "for it. A delegation for this tenant will not resolve this key.",
                tenant_id,
                provider,
                plan,
            )
            return None

        def newer_save(ref: str) -> str:
            return HandlerCredentialRouteWrite.superseded(
                ref,
                "$1::TEXT",
                "$2::TEXT",
                credentials=self._table_credentials,
                routes=self._table_routing_overlay,
            )

        superseded = newer_save("$7::TEXT")

        # Runs after the route write in one statement: the key's own choices
        # change when the route's do, and for a save that came too late for it.
        def chosen_models(when: str) -> str:
            return f"""
            , chosen AS (
              UPDATE {self._table_credentials}
              SET models = NULLIF($10::JSONB, '[]'::JSONB),
                  version = {self._table_credentials}.version + 1
              WHERE api_key_ref = $7::TEXT AND tenant_id = $1::TEXT
                AND revoked_at IS NULL
                AND ({when})
              RETURNING {_CREDENTIAL_STATE_COLUMNS}
            )
            SELECT route.*, (SELECT to_jsonb(chosen) FROM chosen) AS credential_state
            """

        if expected_version is not None:
            rows = await self.db_for(
                self._table_routing_overlay, operation="write"
            ).execute(
                f"""
                WITH route AS (
                UPDATE {self._table_routing_overlay}
                SET backend_id = $3, provider = $4, endpoint_url = $5,
                    model_name = $6, secret_ref = $7, timeout_ms = $8,
                    max_tokens = $9, models = $10::JSONB, version = version + 1,
                    updated_at = NOW()
                WHERE tenant_id = $1 AND task_type = $2 AND version = $11
                  AND NOT EXISTS (SELECT 1 FROM {self._table_credentials}
                      WHERE api_key_ref = $7 AND revoked_at IS NOT NULL)
                  AND NOT {superseded}
                RETURNING {_OVERLAY_STATE_COLUMNS}
                )
                {chosen_models("EXISTS (SELECT 1 FROM route)")}
                FROM route
                """,
                tenant_id,
                BYOK_ALL_TASK_TYPES,
                backend.backend_id,
                backend.provider,
                backend.endpoint_url,
                model,
                api_key_ref,
                backend.timeout_ms,
                backend.max_tokens,
                json.dumps(models or []),
                expected_version,
                tenant=tenant_id,
            )
            if not rows:
                current = await self.db_for(
                    self._table_routing_overlay, operation="write"
                ).execute(
                    f"SELECT version, {newer_save('$3::TEXT')} AS superseded "
                    f"FROM {self._table_routing_overlay} "
                    "WHERE tenant_id = $1 AND task_type = $2",
                    tenant_id,
                    BYOK_ALL_TASK_TYPES,
                    api_key_ref,
                    tenant=tenant_id,
                )
                if current and current[0].get("superseded"):
                    logger.info(_SUPERSEDED_LOG, tenant_id, provider)
                    return None
                logger.warning(
                    "credential_models_version_conflict tenant_id=%s current_version=%s",
                    tenant_id,
                    current[0]["version"] if current else None,
                )
                return None
            return dict(rows[0])

        # The guard is the whole reason this is INSERT ... SELECT ... WHERE
        # NOT EXISTS rather than a plain VALUES upsert. credential-registered
        # and credential-revoked arrive on two topics with no cross-topic
        # ordering guarantee; when the revoke wins the race, _project_revoked
        # has already written a tombstone row carrying revoked_at, and minting
        # a live route from the later register would hand the tenant a working
        # route to a credential they already revoked. ON CONFLICT still covers
        # the ordinary re-delivery case, so the write stays idempotent.
        # OMN-26992: the subqueries of ON CONFLICT ... WHERE read the statement's
        # own snapshot, so a newer save that lands while this statement waits for
        # the row is not seen there. The row's version is: when it is no longer
        # the one this snapshot saw, nothing is written and a new statement looks
        # again. A newer save stores its key before its route, so it is either
        # seen here or writes its route afterwards.
        writes = self._contract["credential_writes"]["deployed_projection"]
        for _ in range(writes["route_write_attempts"]):
            rows = await self.db_for(
                self._table_routing_overlay, operation="write"
            ).execute(
                f"""
                WITH verdict AS (
                SELECT {superseded} AS superseded,
                  EXISTS (SELECT 1 FROM {self._table_credentials}
                    WHERE api_key_ref = $7::TEXT AND revoked_at IS NOT NULL) AS revoked,
                  (SELECT version FROM {self._table_routing_overlay}
                    WHERE tenant_id = $1::TEXT AND task_type = $2::TEXT) AS seen_version
                ), route AS (
                INSERT INTO {self._table_routing_overlay} (
                  tenant_id, task_type, backend_id, provider, endpoint_url, model_name,
                  secret_ref, timeout_ms, max_tokens, created_at, updated_at, models, version
                )
                SELECT
                  $1::TEXT, $2::TEXT, $3::TEXT, $4::TEXT, $5::TEXT, $6::TEXT,
                  $7::TEXT, $8::INTEGER, $9::INTEGER, NOW(), NOW(), $10::JSONB, 1
                WHERE NOT EXISTS (
                  SELECT 1 FROM {self._table_credentials}
                   WHERE api_key_ref = $7::TEXT
                     AND revoked_at IS NOT NULL
                )
                  AND NOT (SELECT superseded FROM verdict)
                ON CONFLICT (tenant_id, task_type) DO UPDATE SET
                  backend_id = EXCLUDED.backend_id,
                  provider = EXCLUDED.provider,
                  endpoint_url = EXCLUDED.endpoint_url,
                  model_name = EXCLUDED.model_name,
                  secret_ref = EXCLUDED.secret_ref,
                  timeout_ms = EXCLUDED.timeout_ms,
                  max_tokens = EXCLUDED.max_tokens,
                  models = EXCLUDED.models,
                  version = {self._table_routing_overlay}.version + 1,
                  updated_at = NOW()
                WHERE NOT EXISTS (SELECT 1 FROM {self._table_credentials}
                    WHERE api_key_ref = $7::TEXT AND revoked_at IS NOT NULL)
                  AND {self._table_routing_overlay}.version IS NOT DISTINCT FROM
                    (SELECT seen_version FROM verdict)
                RETURNING {_OVERLAY_STATE_COLUMNS}
                )
                {
                    chosen_models(
                        "EXISTS (SELECT 1 FROM route) OR (SELECT superseded FROM verdict)"
                    )
                }, verdict.superseded,
                  (route.id IS NULL AND NOT verdict.superseded) AS overtaken
                FROM verdict LEFT JOIN route ON TRUE
                WHERE route.id IS NOT NULL OR NOT verdict.revoked
                """,
                tenant_id,
                BYOK_ALL_TASK_TYPES,
                backend.backend_id,
                backend.provider,
                backend.endpoint_url,
                model,
                api_key_ref,
                backend.timeout_ms,
                backend.max_tokens,
                json.dumps(models or []),
                # OMN-15919: bind app.tenant_id to the tenant this statement
                # actually names. The adapter previously derived the GUC on its
                # own from resolve_read_tenant(None) -- a second resolver that
                # has never seen this row -- so the RLS policy compared a value
                # this writer chose against one it did not.
                tenant=str(tenant_id),
            )
            if not rows or not rows[0].get("overtaken"):
                break
        else:
            raise RuntimeError(
                "the delegation route changed during every attempt to write it"
            )
        if not rows:
            logger.info(
                "credential-registered for tenant_id=%s provider=%s minted no "
                "delegation route: the credential is already revoked, so the "
                "revoke won the cross-topic race and the route stays absent.",
                tenant_id,
                provider,
            )
            return None
        if rows[0].get("superseded"):
            logger.info(_SUPERSEDED_LOG, tenant_id, provider)
            return dict(rows[0])
        logger.info(
            "BYOK delegation route minted for tenant_id=%s provider=%s "
            "backend_id=%s (task_type=%r) -- delegations for this tenant now "
            "resolve cost_tier tenant_byok on their own credential.",
            tenant_id,
            provider,
            backend.backend_id,
            BYOK_ALL_TASK_TYPES,
        )
        return dict(rows[0])

    async def _project_revoked(self, data: dict[str, Any], meta: MessageMeta) -> bool:
        api_key_ref = data.get("api_key_ref")
        tenant_id = data.get("tenant_id")
        if not api_key_ref or not tenant_id:
            logger.warning(
                "credential-revoked missing api_key_ref/tenant_id -- skipping"
            )
            return True
        tenant_id = await self._registry_tenant_uuid(str(tenant_id))

        # OMN-16324: credential-registered and credential-revoked are
        # published to two separate Kafka topics with no cross-topic
        # ordering guarantee (e.g. register-then-immediately-revoke racing
        # different consumer lag on different partitions/topics). A plain
        # "UPDATE ... WHERE revoked_at IS NULL" matches zero rows when the
        # revoke arrives first; the eventual register's own
        # "INSERT ... ON CONFLICT DO UPDATE" would then create the row fresh
        # with revoked_at = NULL, silently un-revoking a credential the
        # customer already revoked.
        #
        # Fix: an UPSERT instead of a bare UPDATE.
        #   * Row already exists (normal order, or a repeat revoke): only
        #     revoked_at changes. COALESCE keeps the earliest revocation
        #     timestamp (idempotent) and this statement never touches
        #     tenant_id/name/provider.
        #   * Row does not exist yet (out-of-order): INSERTs a tombstone row
        #     (name/provider NULL -- not yet known) with revoked_at already
        #     set. _project_registered's own ON CONFLICT DO UPDATE never
        #     touches revoked_at, so when the register event later arrives it
        #     fills in name/provider onto this tombstone without reviving the
        #     credential. created_at on that tombstone records when the
        #     out-of-order revoke was first seen, not the eventual real
        #     registration time -- an acceptable audit-trail tradeoff for a
        #     credential this projection has not been told about yet.
        rows = await self.db_for(self._table_credentials, operation="write").execute(
            f"""
            INSERT INTO {self._table_credentials} (
              api_key_ref, tenant_id, name, provider, created_at, revoked_at
            ) VALUES (
              $1, $2, NULL, NULL, NOW(), NOW()
            )
            ON CONFLICT (api_key_ref) DO UPDATE SET
              revoked_at = COALESCE(
                {self._table_credentials}.revoked_at, EXCLUDED.revoked_at
              ),
              version = {self._table_credentials}.version + 1
            RETURNING {_CREDENTIAL_STATE_COLUMNS}
            """,
            str(api_key_ref),
            str(tenant_id),
            # OMN-15919: bind app.tenant_id to the tenant this statement
            # actually names. The adapter previously derived the GUC on its
            # own from resolve_read_tenant(None) -- a second resolver that
            # has never seen this row -- so the RLS policy compared a value
            # this writer chose against one it did not.
            tenant=str(tenant_id),
        )
        routes = await self._revoke_routing_overlay(
            tenant_id=str(tenant_id), api_key_ref=str(api_key_ref)
        )
        await self._publish_snapshot_if_available(rows[0] if rows else None, meta, data)
        for route in routes:
            await self._publish_snapshot_if_available(
                route, meta, data, table=self._table_routing_overlay
            )
        return True

    async def _revoke_routing_overlay(
        self, *, tenant_id: str, api_key_ref: str
    ) -> list[dict[str, Any]]:
        """Un-point this tenant's route from a revoked credential (OMN-17372).

        NULLs ``secret_ref``; keeps the row. This is a TOMBSTONE, and the
        reducer reads it as an absent credential -- not as a route.

        OMN-18191 corrected the reasoning this method used to carry, which had
        gone stale and was actively misleading. The old text argued that
        deleting the row was the wrong semantic because a tenant with no
        overlay row "falls through to the platform default -- the house
        ladder, on OmniNode's own provider credential", the outcome OMN-17372
        ruling 3 forbids. That has not been true since OMN-17082: a
        customer-attributed tenant with no overlay row is REFUSED by
        ``refuse_keyless_customer_on_cloud`` before tier iteration, so the
        ladder is unreachable for them either way. Keep-the-row survives on
        its remaining merits -- the row records which backend the tenant was
        pointed at, and the grant on this table is SELECT/INSERT/UPDATE only
        so ``DELETE`` would need a migration -- not on the obsolete one.

        What the tombstone is NOT is a state the reducer may treat as
        routable. Until OMN-18191 it did: the blanked row still looked like a
        route, the terminus was told an absent ref meant the customer's own
        auth-free endpoint, and the delegation reached the vendor with no
        credential attached. The reducer now refuses any overlay row whose
        ``secret_ref`` is missing, empty or whitespace on the cloud surface
        (``handler_delegation_routing.delta``), which is what makes a
        withdrawn tenant and a never-keyed tenant one state rather than two
        similar ones. That guard keys on the ABSENCE of a usable ref, not on
        this writer, so a future path that leaves a partial row is covered
        without this method having to be the one that remembers.

        Scoped by ``tenant_id`` AND ``secret_ref`` so revoking one credential
        can never blank another tenant's route, and cannot blank this tenant's
        route if they have since re-registered and the row already points at a
        newer ref.

        Re-registration recovers: a fresh key mints a fresh ref, and
        ``_project_routing_overlay``'s ``ON CONFLICT DO UPDATE`` writes it over
        the NULL.
        """
        rows = await self.db_for(
            self._table_routing_overlay, operation="write"
        ).execute(
            f"""
            UPDATE {self._table_routing_overlay}
               SET secret_ref = NULL, version = version + 1,
                   updated_at = NOW()
             WHERE tenant_id = $1::TEXT
               AND secret_ref = $2::TEXT
            RETURNING {_OVERLAY_STATE_COLUMNS}
            """,
            tenant_id,
            api_key_ref,
            # OMN-15919: bind app.tenant_id to the tenant this statement
            # actually names. The adapter previously derived the GUC on its
            # own from resolve_read_tenant(None) -- a second resolver that
            # has never seen this row -- so the RLS policy compared a value
            # this writer chose against one it did not.
            tenant=str(tenant_id),
        )
        if rows:
            logger.info(
                "credential-revoked un-pointed %d BYOK delegation route(s) for "
                "tenant_id=%s -- the row is KEPT with a NULL secret_ref so the "
                "tenant does not fall back to the platform default ladder.",
                len(rows),
                tenant_id,
            )
        # The blanked routes, each to be published as it now stands (OMN-21217).
        return [dict(row) for row in rows or []]


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s"
    )
    runner = HandlerTenantCredentialsProjectionRunner()
    asyncio.run(runner.run())
