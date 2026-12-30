# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Atomic whole-list credential route replacement at the database boundary."""

from __future__ import annotations

from collections.abc import Callable
from types import MappingProxyType
from typing import Any

from omnibase_core.models.projection.model_upsert_plan import build_upsert_plan

from omnimarket.handlers.routing.byok_provider_backends import (
    BYOK_MODEL_UNRESOLVED,
)
from omnimarket.models.model_credential_route_write import ModelCredentialRouteWrite
from omnimarket.models.model_credential_row_write import ModelCredentialRowWrite

_CREDENTIALS = "tenant_inference_credentials"
_ROUTES = "delegation_routing_tenant_overlay"


def registered_model(data: dict[str, Any]) -> str:
    metadata = data.get("metadata")
    model = metadata.get("model") if isinstance(metadata, dict) else None
    if isinstance(model, str) and model.strip():
        return model.strip()
    return BYOK_MODEL_UNRESOLVED


def registered_models(data: dict[str, Any]) -> list[str]:
    models = data.get("models")
    if models is None:
        model = registered_model(data)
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


class HandlerCredentialRouteWrite:
    """Bind one guarded SQL statement for the existing projection writer."""

    @staticmethod
    def superseded(
        ref: str,
        tenant: str,
        task_type: str,
        *,
        credentials: str = _CREDENTIALS,
        routes: str = _ROUTES,
    ) -> str:
        """SQL: a newer committed save keeps the route from the key ``ref`` (OMN-26992 AC16).

        Two saves of one company have no order between their events, so the
        older one can arrive last. The rule is the selector's
        (``tenant_key_selection._newest_revision_per_slot``), except that an
        expiry date is not read: only live keys count, the highest revision of
        the slot decides, and a key without a revision gives way only to a
        winner that was stored after it, so a writer rolled back to an older
        build still gets its route. An undone save is revoked and holds nothing
        back. ``'provider'`` is the selector's ``BETA_KEY_SLOT``.

        A company without a route row always gets one: the newer save may have
        stored its key and failed before its route.
        """
        return (
            f"EXISTS (SELECT 1 FROM {credentials} mine JOIN {credentials} newest "
            f"ON newest.api_key_ref = (SELECT live.api_key_ref FROM {credentials} live "
            "WHERE live.tenant_id = mine.tenant_id AND live.provider = mine.provider "
            "AND COALESCE(live.workspace_id, '') = COALESCE(mine.workspace_id, '') "
            "AND COALESCE(live.member_id, '') = COALESCE(mine.member_id, '') "
            "AND COALESCE(live.key_slot, 'provider') = COALESCE(mine.key_slot, 'provider') "
            "AND live.winner_revision IS NOT NULL AND live.revoked_at IS NULL "
            "AND live.bound_host IS NULL ORDER BY live.winner_revision DESC LIMIT 1) "
            f"WHERE mine.api_key_ref = {ref} "
            "AND (mine.winner_revision < newest.winner_revision "
            "OR (mine.winner_revision IS NULL AND mine.created_at <= newest.created_at)) "
            f"AND EXISTS (SELECT 1 FROM {routes} held WHERE held.tenant_id = {tenant} "
            f"AND held.task_type = {task_type}))"
        )

    @staticmethod
    def handle(
        row: dict[str, object], expected_version: int | None
    ) -> ModelCredentialRouteWrite:
        """Own the complete route SQL; adapters only execute this bound plan."""
        sqlite_write, parameters = HandlerCredentialRouteWrite.statement(
            row, expected_version, postgres=False
        )
        postgres_write, _ = HandlerCredentialRouteWrite.statement(
            row, expected_version, postgres=True
        )
        return ModelCredentialRouteWrite(
            row=MappingProxyType(dict(row)),
            expected_version=expected_version,
            parameters=MappingProxyType(parameters),
            sqlite_write=sqlite_write,
            # OMN-26992: the check for a newer save and the write are one step only
            # when they see the same rows. The lock is a statement of its own and
            # comes first, so the write's snapshot is taken after the save before.
            postgres_write=(
                "SELECT pg_advisory_xact_lock("
                "hashtextextended('credential-route:' || %(tenant_id)s, 0)); "
                f"{postgres_write}"
            ),
            sqlite_read=(
                "SELECT version FROM delegation_routing_tenant_overlay "
                "WHERE tenant_id = :tenant_id AND task_type = :task_type"
            ),
            postgres_read=(
                "SELECT version FROM delegation_routing_tenant_overlay "
                "WHERE tenant_id = %(tenant_id)s AND task_type = %(task_type)s"
            ),
            sqlite_models_write=(
                # An empty choice is an unknown one: NULL, as a revoke-first
                # delivery order leaves it. The version rises as the runner's
                # does (OMN-21217), so both stores hold the same row.
                "UPDATE tenant_inference_credentials SET models = NULLIF(:models, '[]'), "
                "version = version + 1 "
                "WHERE tenant_id = :tenant_id AND api_key_ref = :secret_ref "
                "AND revoked_at IS NULL RETURNING api_key_ref"
                if row.get("secret_ref") is not None
                else None
            ),
            # The same choice on Postgres, in the route write's transaction.
            # The version rises as the asynchronous writer's does, so a state
            # row read back afterwards never undoes this write.
            postgres_models_write=(
                "UPDATE tenant_inference_credentials "
                "SET models = NULLIF(%(models)s::JSONB, '[]'::JSONB), "
                "version = version + 1 "
                "WHERE tenant_id = %(tenant_id)s AND api_key_ref = %(secret_ref)s "
                "AND revoked_at IS NULL RETURNING api_key_ref"
                if row.get("secret_ref") is not None
                else None
            ),
        )

    @staticmethod
    def late_models(row: dict[str, object]) -> ModelCredentialRouteWrite:
        """The key's own models, for a save that came too late for the route.

        OMN-26992: the older key answers with them if the newer save is undone.
        """

        def write(bind: Callable[[str], str], models: str) -> str:
            return (
                f"UPDATE {_CREDENTIALS} SET models = {models}, version = version + 1 "
                f"WHERE tenant_id = {bind('tenant_id')} "
                f"AND api_key_ref = {bind('secret_ref')} "
                "AND revoked_at IS NULL RETURNING version"
            )

        def read(bind: Callable[[str], str]) -> str:
            return (
                f"SELECT version FROM {_CREDENTIALS} "
                f"WHERE api_key_ref = {bind('secret_ref')}"
            )

        def named(key: str) -> str:
            return f":{key}"

        def pyformat(key: str) -> str:
            return f"%({key})s"

        return ModelCredentialRouteWrite(
            row=MappingProxyType(dict(row)),
            expected_version=None,
            parameters=MappingProxyType(dict(row)),
            sqlite_write=write(named, "NULLIF(:models, '[]')"),
            postgres_write=write(pyformat, "NULLIF(%(models)s::JSONB, '[]'::JSONB)"),
            sqlite_read=read(named),
            postgres_read=read(pyformat),
        )

    @staticmethod
    def statement(
        row: dict[str, object],
        expected_version: int | None,
        *,
        postgres: bool,
    ) -> tuple[str, dict[str, object]]:
        """One guarded statement; expected-version writes never insert missing rows.

        Identifier validation is delegated to the canonical upsert-plan builder.
        The credential tombstone guard and the newer-save guard also apply to the
        conflict-update arm.
        """
        table = "delegation_routing_tenant_overlay"
        build_upsert_plan(table=table, conflict_key="tenant_id,task_type", row=row)
        bind: Callable[[str], str] = (
            (lambda key: f"%({key})s") if postgres else (lambda key: f":{key}")
        )
        params = dict(row)
        guard = (
            "NOT EXISTS (SELECT 1 FROM tenant_inference_credentials "
            f"WHERE api_key_ref = {bind('secret_ref')} AND revoked_at IS NOT NULL) "
            f"AND NOT {HandlerCredentialRouteWrite.superseded(bind('secret_ref'), bind('tenant_id'), bind('task_type'))}"
        )
        fields = [
            key for key in row if key not in {"tenant_id", "task_type", "created_at"}
        ]
        if expected_version is not None:
            params["expected_version"] = expected_version
            updates = ", ".join(f"{key} = {bind(key)}" for key in fields)
            statement = (
                f"UPDATE {table} SET {updates}, version = version + 1 "
                f"WHERE tenant_id = {bind('tenant_id')} AND task_type = {bind('task_type')} "
                f"AND version = {bind('expected_version')} AND {guard} RETURNING version"
            )
        else:
            keys = list(row)
            updates = ", ".join(f"{key} = EXCLUDED.{key}" for key in fields)
            statement = (
                f"INSERT INTO {table} ({', '.join(keys)}, version) "
                f"SELECT {', '.join(bind(key) for key in keys)}, 1 WHERE {guard} "
                f"ON CONFLICT (tenant_id, task_type) DO UPDATE SET {updates}, "
                f"version = {table}.version + 1 WHERE {guard} RETURNING version"
            )
        return statement, params


class HandlerCredentialRowWrite:
    """The credential catalog row's register and revoke as one atomic statement.

    OMN-21217: the same writes the asynchronous runner makes
    (``handler_tenant_credentials_projection``), with the version raised in
    SQL on conflict, so the sync stores hold the runner's versions without a
    read-then-write that two writers could interleave.
    """

    @staticmethod
    def registered(row: dict[str, object]) -> ModelCredentialRowWrite:
        """Insert, or overwrite the named columns and raise the version.

        ``row`` names only the columns the event carries; an absent optional
        column is left as stored, as the runner's COALESCE leaves it.
        """
        build_upsert_plan(table=_CREDENTIALS, conflict_key="api_key_ref", row=row)
        columns = list(row)
        updates = ", ".join(
            f"{column} = EXCLUDED.{column}"
            for column in columns
            if column != "api_key_ref"
        )

        def statement(bind: Callable[[str], str], now: str) -> str:
            return (
                f"INSERT INTO {_CREDENTIALS} ({', '.join(columns)}, created_at, version) "
                f"VALUES ({', '.join(bind(column) for column in columns)}, {now}, 1) "
                f"ON CONFLICT (api_key_ref) DO UPDATE SET {updates}, "
                f"version = COALESCE({_CREDENTIALS}.version, 0) + 1 RETURNING version"
            )

        return ModelCredentialRowWrite(
            tenant_id=str(row["tenant_id"]),
            parameters=MappingProxyType(dict(row)),
            sqlite_write=statement(lambda key: f":{key}", ":now"),
            postgres_write=statement(lambda key: f"%({key})s", "NOW()"),
        )

    @staticmethod
    def revoked(api_key_ref: str, tenant_id: str) -> ModelCredentialRowWrite:
        """Tombstone an unknown key, else keep the earliest revoked_at; raise the version."""

        def statement(bind: Callable[[str], str], now: str) -> str:
            return (
                f"INSERT INTO {_CREDENTIALS} "
                "(api_key_ref, tenant_id, name, provider, created_at, revoked_at, version) "
                f"VALUES ({bind('api_key_ref')}, {bind('tenant_id')}, NULL, NULL, "
                f"{now}, {now}, 1) ON CONFLICT (api_key_ref) DO UPDATE SET "
                f"revoked_at = COALESCE({_CREDENTIALS}.revoked_at, EXCLUDED.revoked_at), "
                f"version = COALESCE({_CREDENTIALS}.version, 0) + 1 RETURNING version"
            )

        return ModelCredentialRowWrite(
            tenant_id=tenant_id,
            parameters=MappingProxyType(
                {"api_key_ref": api_key_ref, "tenant_id": tenant_id}
            ),
            sqlite_write=statement(lambda key: f":{key}", ":now"),
            postgres_write=statement(lambda key: f"%({key})s", "NOW()"),
        )
