# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store-neutral writes of the tenant BYOK credential projection.

The deployed writer is ``HandlerTenantCredentialsProjectionRunner`` (async,
asyncpg, row-level-security tenant binding). These functions give the local
store the SAME rows from the same two events through the store-neutral
``upsert_returning`` the SQLite adapter and the Postgres sync adapter both
implement, so no Postgres-only SQL (``$n``, ``::TYPE``, ``NOW()`` as text) is
reachable from the SQLite path.

Every rule the runner's SQL encodes is kept here, in the same order:

* a register writes the catalog row, then mints the route only if the key is
  not already revoked (a revoke can win the cross-topic race and leave a
  tombstone first);
* a register never touches ``created_at`` or ``revoked_at`` of an existing row,
  so it fills a tombstone in without reviving it;
* a revoke keeps the earliest ``revoked_at`` and inserts a tombstone when the
  key is unknown;
* a revoke blanks ``secret_ref`` on the route that points at that key only, and
  keeps the row;
* an undeclared provider is catalogued and left unrouted, never routed to a
  platform backend.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Protocol, cast

from omnimarket.handlers.routing.byok_provider_backends import (
    BYOK_MODEL_UNRESOLVED,
)
from omnimarket.handlers.routing.registered_endpoint_backend import (
    registered_endpoint_backend,
)
from omnimarket.handlers.tenant_identity_forms import sync_tenant_identity_forms
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_credential_route_write import (
    HandlerCredentialRouteWrite,
    HandlerCredentialRowWrite,
)
from omnimarket.projection.protocol_database import (
    ProtocolProjectionAttestedWrite,
    ProtocolProjectionDatabaseSync,
)
from omnimarket.protocols.protocol_credential_last_used_write import (
    ProtocolCredentialLastUsedWrite,
    credential_used_at_instant,
)
from omnimarket.protocols.protocol_credential_route_write import (
    ProtocolCredentialRouteWrite,
)
from omnimarket.protocols.protocol_credential_row_write import (
    ProtocolCredentialRowWrite,
)
from omnimarket.routing.tenant_overlay_resolver import BYOK_ALL_TASK_TYPES

if TYPE_CHECKING:
    from omnimarket.projection.credential_publisher import ModelCredentialRevokedEvent

CREDENTIALS_TABLE = "tenant_inference_credentials"
OVERLAY_TABLE = "delegation_routing_tenant_overlay"
logger = logging.getLogger(__name__)


class ProtocolCredentialStore(
    ProtocolProjectionDatabaseSync, ProtocolProjectionAttestedWrite, Protocol
):
    """A store that reads rows and takes attested upserts: SQLite and Postgres sync."""


_SECRET_SHAPED_KEYS = ("value", "key_value", "secret", "api_key")
# OMN-20991 adds expires_at: an event without it never erases a stored date.
# OMN-21012 adds bound_host and OMN-20967 adds workspace_id on the same terms,
# and OMN-26992 AC16 the key slot and the writer's revision for it.
_REGISTERED_OPTIONAL_COLUMNS = (
    "fingerprint",
    "set_at",
    "expires_at",
    "bound_host",
    "workspace_id",
    "key_slot",
    "member_id",
    "winner_revision",
)
_NOW = "NOW()"


def _metadata(data: dict[str, Any]) -> dict[str, Any]:
    metadata = data.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _plan(data: dict[str, Any]) -> str | None:
    plan = _metadata(data).get("plan")
    return str(plan) if plan else None


def _model(data: dict[str, Any]) -> str:
    model = _metadata(data).get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    return BYOK_MODEL_UNRESOLVED


def registered_models(data: dict[str, Any]) -> list[str]:
    models = data.get("models")
    if models is None:
        model = _model(data)
        return [] if model == BYOK_MODEL_UNRESOLVED else [model]
    if (
        not isinstance(models, list)
        or not models
        or any(
            not isinstance(model, str) or not model.strip() or len(model) > 200
            for model in models
        )
        or len(set(models)) != len(models)
    ):
        raise ValueError(
            "credential models must be a nonempty ordered list of distinct provider IDs"
        )
    return models


def registered_expected_version(data: dict[str, Any]) -> int | None:
    version = data.get("expected_version")
    if version is not None and (type(version) is not int or version < 1):
        raise ValueError("credential expected_version must be a positive integer")
    return version


def apply_credential_registered(
    data: dict[str, Any], db: ProtocolCredentialStore
) -> bool:
    """Catalog the key, then mint its route unless it is already revoked."""
    api_key_ref = data.get("api_key_ref")
    tenant_id = data.get("tenant_id")
    provider = data.get("provider")
    name = data.get("name")
    if not api_key_ref or not tenant_id or not provider or not name:
        return True
    for leak_key in _SECRET_SHAPED_KEYS:
        if leak_key in data:
            raise ValueError(
                f"credential-registered payload carries a secret-shaped field "
                f"{leak_key!r} -- refusing to project"
            )
    registered_endpoint_backend(
        str(provider),
        plan=_plan(data),
        base_url=_metadata(data).get("base_url"),
        connection_id=_metadata(data).get("connection_id"),
    )
    tenant = str(tenant_id)
    models = registered_models(data)
    expected_version = registered_expected_version(data)
    row: dict[str, object] = {
        "api_key_ref": str(api_key_ref),
        "tenant_id": tenant,
        "name": str(name),
        "provider": str(provider),
    }
    # A locally set key carries its fingerprint and set time; an event without
    # them (a hosted producer) never erases one already stored -- the runner's
    # COALESCE does the same on Postgres.
    for column in _REGISTERED_OPTIONAL_COLUMNS:
        if data.get(column) is not None:
            # OMN-26992: the revision is compared as a number, so it stays one.
            row[column] = (
                int(data[column]) if column == "winner_revision" else str(data[column])
            )
    if isinstance(db, ProtocolCredentialRowWrite):
        # OMN-21217: a register over a stored row (a tombstone included) raises
        # its version by one in the same statement, as the runner's ON CONFLICT
        # does, so concurrent writers never lose an increment.
        db.write_credential_row(HandlerCredentialRowWrite.registered(row))
    else:
        db.upsert_returning(
            CREDENTIALS_TABLE,
            "api_key_ref",
            row,
            tenant=tenant,
            insert_only_columns=frozenset({"created_at"}),
            sql_expression_columns={"created_at": _NOW},
        )
    _apply_routing_overlay(
        db,
        tenant_id=tenant,
        provider=str(provider),
        api_key_ref=str(api_key_ref),
        plan=_plan(data),
        model=models[0] if models else _model(data),
        models=models,
        expected_version=expected_version,
        base_url=_metadata(data).get("base_url"),
        connection_id=_metadata(data).get("connection_id"),
    )
    return True


def _apply_routing_overlay(
    db: ProtocolCredentialStore,
    *,
    tenant_id: str,
    provider: str,
    api_key_ref: str,
    plan: str | None,
    model: str,
    models: list[str],
    expected_version: int | None,
    base_url: object = None,
    connection_id: object = None,
) -> bool:
    backend = registered_endpoint_backend(
        provider, plan=plan, base_url=base_url, connection_id=connection_id
    )
    if backend is None:
        return False
    catalogued = db.query(CREDENTIALS_TABLE, {"api_key_ref": api_key_ref})
    if catalogued and catalogued[0].get("revoked_at") is not None:
        return False
    if isinstance(db, ProtocolCredentialRouteWrite):
        now = datetime.now(UTC).isoformat()
        applied, current_version = _replace_credential_route(
            db,
            {
                "tenant_id": tenant_id,
                "task_type": BYOK_ALL_TASK_TYPES,
                "backend_id": backend.backend_id,
                "provider": backend.provider,
                "endpoint_url": backend.endpoint_url,
                "model_name": model,
                "models": models,
                "secret_ref": api_key_ref,
                "timeout_ms": backend.timeout_ms,
                "max_tokens": backend.max_tokens,
                "created_at": now,
                "updated_at": now,
            },
            expected_version,
        )
        if not applied:
            logger.warning(
                "credential_models_version_conflict tenant_id=%s current_version=%s",
                tenant_id,
                current_version,
            )
        return applied
    if expected_version is not None or len(models) > 1:
        raise TypeError(
            "Credential route store does not support atomic version replacement"
        )
    db.upsert_returning(
        OVERLAY_TABLE,
        "tenant_id,task_type",
        {
            "tenant_id": tenant_id,
            "task_type": BYOK_ALL_TASK_TYPES,
            "backend_id": backend.backend_id,
            "provider": backend.provider,
            "endpoint_url": backend.endpoint_url,
            "model_name": model,
            "secret_ref": api_key_ref,
            "timeout_ms": backend.timeout_ms,
            "max_tokens": backend.max_tokens,
        },
        tenant=tenant_id,
        insert_only_columns=frozenset({"created_at"}),
        sql_expression_columns={"created_at": _NOW, "updated_at": _NOW},
    )
    return True


def apply_credential_revoked(data: dict[str, Any], db: ProtocolCredentialStore) -> bool:
    """Revoke the key (a tombstone when unknown), then blank its route."""
    api_key_ref = data.get("api_key_ref")
    tenant_id = data.get("tenant_id")
    if not api_key_ref or not tenant_id:
        return True
    ref = str(api_key_ref)
    tenant = str(tenant_id)
    if isinstance(db, ProtocolCredentialRowWrite):
        # OMN-21217: one statement, as the runner's: tombstone an unknown key,
        # else keep the earliest revoked_at; the version rises in SQL on every
        # revoke over a stored row, a repeated one included.
        db.write_credential_row(HandlerCredentialRowWrite.revoked(ref, tenant))
    else:
        catalogued = db.query(CREDENTIALS_TABLE, {"api_key_ref": ref})
        if not catalogued or catalogued[0].get("revoked_at") is None:
            db.upsert_returning(
                CREDENTIALS_TABLE,
                "api_key_ref",
                {
                    "api_key_ref": ref,
                    "tenant_id": tenant,
                    "name": None,
                    "provider": None,
                },
                tenant=tenant,
                insert_only_columns=frozenset(
                    {"tenant_id", "name", "provider", "created_at"}
                ),
                sql_expression_columns={"created_at": _NOW, "revoked_at": _NOW},
            )
    # OMN-21819: a route may be stamped with the tenant's name or its registry
    # UUID; blank the revoked key's route in whichever form holds it.
    routes = [
        route
        for tenant_form in sync_tenant_identity_forms(db, tenant)
        for route in db.query(
            OVERLAY_TABLE, {"tenant_id": tenant_form, "secret_ref": ref}
        )
    ]
    for route in routes:
        # Schema versions are integers; generic projection rows erase that type.
        if isinstance(db, ProtocolCredentialRouteWrite):
            # The read can precede another registration. CAS must occur at the
            # database boundary; a stale revoke must not overwrite its winner.
            _replace_credential_route(
                db,
                {
                    column: (None if column == "secret_ref" else route[column])
                    for column in (
                        "tenant_id",
                        "task_type",
                        "backend_id",
                        "provider",
                        "endpoint_url",
                        "model_name",
                        "models",
                        "secret_ref",
                        "timeout_ms",
                        "max_tokens",
                        "created_at",
                    )
                    if column in route
                }
                | {"updated_at": datetime.now(UTC).isoformat()},
                int(cast(int, route["version"])),
            )
            continue
        kept = {
            column: route[column]
            for column in (
                "tenant_id",
                "task_type",
                "backend_id",
                "provider",
                "endpoint_url",
                "model_name",
                "timeout_ms",
                "max_tokens",
            )
        }
        for column in ("models", "version"):
            if column in route:
                kept[column] = route[column]
        if "version" in route:
            kept["version"] = int(cast(int, route["version"])) + 1
        db.upsert_returning(
            OVERLAY_TABLE,
            "tenant_id,task_type",
            {**kept, "secret_ref": None},
            # The route's own stored form, which can differ from the event's
            # (OMN-21819); the tenant GUC must match the row it rewrites.
            tenant=str(route["tenant_id"]),
            # The row exists, so only the DO UPDATE arm runs; created_at is
            # named for the INSERT arm's NOT NULL check and is never rewritten.
            insert_only_columns=frozenset({"created_at"}),
            sql_expression_columns={"created_at": _NOW, "updated_at": _NOW},
        )
    return True


def apply_credential_last_used(
    api_key_ref: str | None,
    used_at: str,
    db: object,
    *,
    tenant_id: str | None = None,
) -> bool:
    """Record that a run used the key, moving ``last_used_at`` forward only.

    OMN-19996. ``api_key_ref`` is the run's ``secret_ref``; a run that resolved
    no credential names none and records nothing. A ``tenant_id`` limits the
    write to that tenant's row; ``None`` adds no tenant predicate, for one
    install's own local store, whose keys carry the tenant given to
    ``onex secret`` rather than the install's identity. A ref with no row (a house key) creates no row, and an
    earlier instant never lowers a later one. The time is normalised to UTC
    before it reaches the store; a time with no offset raises ``ValueError``.
    Returns whether a row changed, and ``False`` for a store without that write.
    """
    if not api_key_ref:
        return False
    utc_used_at = credential_used_at_instant(used_at).isoformat()
    if not isinstance(db, ProtocolCredentialLastUsedWrite):
        return False
    return db.record_credential_last_used(
        str(api_key_ref), utc_used_at, tenant_id=tenant_id
    )


class HandlerHostKeyList:
    """The keys this host's review gateway reads beside the local store (OMN-28814).

    A central registration is listed in a sibling of the local store file, which
    leaves the local store file as it was. The gateway reads both files, and a
    published revoke marks the key revoked in each file that lists it.
    """

    def store_for(self, store: Any, store_choice: str) -> Any:
        """The store whose catalog records a registration made with ``--store``."""
        if store_choice != "central":
            return store
        return type(store)(db_path=self._list_path(store.db_path))

    def fold(
        self,
        record: Callable[..., None],
        key_store: Callable[[], Any],
        response: Any,
        tenant: str,
        store_choice: str = "local",
    ) -> None:
        """Record a registration in the catalog its ``--store`` choice belongs to."""
        record(response, tenant, self.store_for(key_store(), store_choice))

    def catalog(
        self, db_path: Path, open_catalog: Callable[[Path], Any]
    ) -> SimpleNamespace:
        """The local catalog's rows, followed by the host key list's key rows."""
        listed = self._list_path(db_path)

        def query(
            table: str, filters: dict[str, object] | None = None
        ) -> list[dict[str, object]]:
            rows = list(open_catalog(db_path).query(table, filters))
            if table == CREDENTIALS_TABLE and listed.exists():
                rows += open_catalog(listed).query(table, filters)
            return rows

        return SimpleNamespace(query=query)

    def handle(
        self,
        request: ModelCredentialRevokedEvent,
        db_path: Path,
        open_catalog: Callable[[Path], Any],
    ) -> bool:
        """Mark the key revoked in each catalog file on this host that lists it."""
        from omnimarket.projection.credential_publisher import CredentialStoreError

        marked = False
        try:
            for path in (db_path, self._list_path(db_path)):
                if not path.exists():
                    continue
                catalog = open_catalog(path)
                if catalog.query(
                    CREDENTIALS_TABLE, {"api_key_ref": request.api_key_ref}
                ):
                    apply_credential_revoked(request.model_dump(), catalog)
                    marked = True
        except Exception as error:
            raise CredentialStoreError(
                "the revoke was published, but this host's key catalog was not "
                f"marked: {type(error).__name__}: {error}"
            ) from error
        return marked

    def marking(
        self,
        register_on_bus: Callable[..., Awaitable[Any]],
        api_key_ref: str,
        tenant_id: str,
        db_path: Path,
        open_catalog: Callable[[Path], Any],
    ) -> Callable[..., Awaitable[Any]]:
        """``register_on_bus`` for a revoke: mark this host once it is published."""
        from omnimarket.projection.credential_publisher import (
            CredentialStoreDeleteRejectedError,
            ModelCredentialRevokedEvent,
        )

        async def publish_then_mark(
            register: Callable[..., Awaitable[Any]], *, lane: str | None
        ) -> Any:
            revoked = ModelCredentialRevokedEvent(
                tenant_id=tenant_id, api_key_ref=api_key_ref
            )
            try:
                response = await register_on_bus(register, lane=lane)
            except CredentialStoreDeleteRejectedError:
                # Raised only after the broker acknowledged the revoke.
                self.handle(revoked, db_path, open_catalog)
                raise
            self.handle(revoked, db_path, open_catalog)
            return response

        return publish_then_mark

    def _list_path(self, db_path: Path) -> Path:
        return db_path.with_name(f"{db_path.stem}-host-keys{db_path.suffix}")


__all__ = [
    "CREDENTIALS_TABLE",
    "OVERLAY_TABLE",
    "ProtocolCredentialStore",
    "apply_credential_last_used",
    "apply_credential_registered",
    "apply_credential_revoked",
]


def _replace_credential_route(
    db: ProtocolCredentialRouteWrite,
    row: dict[str, object],
    expected_version: int | None,
) -> tuple[bool, int | None]:
    """Prepare domain SQL here; each driver retains its one atomic transaction."""
    return db.replace_credential_route(
        HandlerCredentialRouteWrite.prepare(row, expected_version)
    )
