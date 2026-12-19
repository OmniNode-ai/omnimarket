# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Existing named credential/overlay rows stay compatible with the UUID writer (OMN-21819).

``OMN-26730`` (#6988) switched ``HandlerTenantCredentialsProjectionRunner`` to
resolve tenant slugs to registry UUIDs in ``_project_registered`` and
``_project_revoked``, and ``OMN-21819`` Stage 1 (#4766) updated the sync/local
readers and revocation store. These tests pin the remaining named-row paths on
the deployed async projection and routing overlay resolver:

1. ``_project_revoked`` (via ``_revoke_routing_overlay``) blanks an existing
   slug-stamped ``delegation_routing_tenant_overlay`` row when revoking by
   either slug or UUID, with per-row RLS ``tenant`` binding.
2. ``resolve_tenant_overlay`` finds an existing slug-stamped overlay row when
   called with the tenant's UUID (preferring the requested form when both exist).
3. ``_project_last_used`` updates ``last_used_at`` on an existing slug-stamped
   ``tenant_inference_credentials`` row when a terminal arrives with the UUID.
4. Missing/ambiguous ``tenant_registry_mirror`` rows keep exact-string scoping,
   and unrelated tenants' rows are never touched or returned.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from omnimarket.events.topics import DELEGATE_SKILL_COMPLETED_TOPIC_V1
from omnimarket.nodes.node_delegation_orchestrator.models import ModelDelegationRequest
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    delta,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_projection import (
    HandlerTenantCredentialsProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.tenant_registry_resolution import (
    TENANT_REGISTRY_MIRROR_TABLE,
)
from omnimarket.routing.tenant_overlay_resolver import (
    BYOK_ALL_TASK_TYPES,
    TENANT_CREDENTIALS_TABLE,
    TENANT_OVERLAY_TABLE,
    resolve_tenant_overlay,
)

pytestmark = pytest.mark.unit

TOPIC_REVOKED = "onex.evt.omnimarket.credential-revoked.v1"

SLUG = "acme-named"
TENANT_UUID = UUID("8044e4eb-0e41-4f94-ad61-ab63064f4198")
OTHER_SLUG = "other-named"
OTHER_UUID = UUID("11111111-2222-4333-8444-555555555555")
PROVIDER = "openrouter"
REF_A = f"cred_{SLUG}_{PROVIDER}_aaaa1111"
REF_OTHER = f"cred_{OTHER_SLUG}_{PROVIDER}_bbbb2222"
USED_AT = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _meta() -> MessageMeta:
    return MessageMeta(partition=0, offset=0, fallback_id="fallback-omn21819")


class _FakeMirrorAndOverlayWorld:
    """In-memory Postgres-like store for projection and overlay reads/writes."""

    def __init__(
        self,
        *,
        mirror: list[tuple[str, UUID]] | None = None,
        credentials: dict[str, dict[str, Any]] | None = None,
        overlay: dict[tuple[str, str], dict[str, Any]] | None = None,
    ) -> None:
        self.mirror: list[tuple[str, UUID]] = (
            [(SLUG, TENANT_UUID), (OTHER_SLUG, OTHER_UUID)]
            if mirror is None
            else list(mirror)
        )
        self.credentials: dict[str, dict[str, Any]] = dict(credentials or {})
        self.overlay: dict[tuple[str, str], dict[str, Any]] = dict(overlay or {})
        self.rls_tenants: list[str | None] = []

    async def fetchval(self, sql: str, *args: object) -> object:
        assert "tenant_registry_mirror" in sql
        param = args[0]
        select_clause = sql.split("FROM", 1)[0]
        want_slug = "tenant_slug" in select_clause
        if isinstance(param, UUID):
            matches = [s if want_slug else u for s, u in self.mirror if u == param]
            return matches[0] if len(matches) == 1 else None
        matches = [s if want_slug else u for s, u in self.mirror if s == str(param)]
        return matches[0] if len(matches) == 1 else None

    async def fetch(self, sql: str, *args: object) -> list[dict[str, object]]:
        assert "tenant_registry_mirror" in sql
        param = args[0]
        if isinstance(param, UUID):
            return [
                {"tenant_slug": s, "tenant_uuid": u}
                for s, u in self.mirror
                if u == param
            ]
        return [
            {"tenant_slug": s, "tenant_uuid": u}
            for s, u in self.mirror
            if s == str(param)
        ]

    async def fetchrow(self, sql: str, *args: object) -> dict[str, object] | None:
        rows = await self.fetch(sql, *args)
        return rows[0] if len(rows) == 1 else None

    async def execute(
        self, sql: str, *args: Any, **kwargs: Any
    ) -> list[dict[str, Any]]:
        tenant_guc = kwargs.get("tenant")
        self.rls_tenants.append(None if tenant_guc is None else str(tenant_guc))

        if f"FROM {TENANT_REGISTRY_MIRROR_TABLE}" in sql:
            return await self.fetch(sql, *args)

        if f"INSERT INTO {TENANT_CREDENTIALS_TABLE}" in sql:
            ref = str(args[0])
            tenant = str(args[1])
            existing = self.credentials.get(ref)
            if existing is None:
                row = {
                    "api_key_ref": ref,
                    "tenant_id": tenant,
                    "name": None,
                    "provider": None,
                    "created_at": USED_AT,
                    "revoked_at": USED_AT,
                    "version": 1,
                    "last_used_at": None,
                }
                self.credentials[ref] = row
                return [dict(row)]
            if existing.get("revoked_at") is None:
                existing["revoked_at"] = USED_AT
            existing["version"] = int(existing.get("version", 1)) + 1
            return [dict(existing)]

        if f"UPDATE {TENANT_OVERLAY_TABLE}" in sql and "SET secret_ref = NULL" in sql:
            ref = str(args[1])
            tenant_filter = args[0]
            candidates = (
                {str(t) for t in tenant_filter}
                if isinstance(tenant_filter, list | tuple | set)
                else {str(tenant_filter)}
            )
            matched: list[dict[str, Any]] = []
            for (row_tenant, _task_type), row in self.overlay.items():
                if row_tenant in candidates and row.get("secret_ref") == ref:
                    if not isinstance(tenant_filter, list | tuple | set):
                        assert tenant_guc == row_tenant, (
                            f"RLS tenant GUC {tenant_guc!r} != row tenant {row_tenant!r}"
                        )
                    row["secret_ref"] = None
                    row["version"] = int(row.get("version", 1)) + 1
                    matched.append(dict(row))
            return matched

        if f"UPDATE {TENANT_CREDENTIALS_TABLE}" in sql and "SET last_used_at" in sql:
            ref = str(args[0])
            used_at = args[1]
            tenant_filter = args[2]
            candidates = (
                {str(t) for t in tenant_filter}
                if isinstance(tenant_filter, list | tuple | set)
                else {str(tenant_filter)}
            )
            row = self.credentials.get(ref)
            if row is not None and row.get("tenant_id") in candidates:
                current = row.get("last_used_at")
                if current is None or current < used_at:
                    row["last_used_at"] = used_at
                    return [dict(row)]
            return []

        return []

    def query(
        self, table: str, filters: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        if table == TENANT_REGISTRY_MIRROR_TABLE:
            rows: list[dict[str, object]] = [
                {"tenant_slug": s, "tenant_uuid": str(u)} for s, u in self.mirror
            ]
        elif table == TENANT_OVERLAY_TABLE:
            rows = list(self.overlay.values())
        elif table == TENANT_CREDENTIALS_TABLE:
            rows = list(self.credentials.values())
        else:
            rows = []
        return [
            dict(r)
            for r in rows
            if all(r.get(k) == v for k, v in (filters or {}).items())
        ]


def _runner(
    world: _FakeMirrorAndOverlayWorld,
) -> HandlerTenantCredentialsProjectionRunner:
    runner = HandlerTenantCredentialsProjectionRunner()
    runner._db = cast(Any, world)
    return runner


def _overlay_row(
    tenant: str,
    ref: str,
    *,
    model: str = "named/model",
    task_type: str = BYOK_ALL_TASK_TYPES,
) -> dict[str, Any]:
    return {
        "id": 1,
        "tenant_id": tenant,
        "task_type": task_type,
        "backend_id": "byok-openrouter",
        "provider": PROVIDER,
        "endpoint_url": "https://openrouter.ai/api/v1",
        "model_name": model,
        "secret_ref": ref,
        "timeout_ms": 30_000,
        "max_tokens": 4096,
        "models": [model],
        "version": 1,
    }


def _cred_row(tenant: str, ref: str, *, model: str = "named/model") -> dict[str, Any]:
    return {
        "api_key_ref": ref,
        "tenant_id": tenant,
        "name": "named-key",
        "provider": PROVIDER,
        "models": [model],
        "revoked_at": None,
        "expires_at": None,
        "bound_host": None,
        "version": 1,
        "last_used_at": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked_as", [SLUG, str(TENANT_UUID)])
async def test_async_revoke_blanks_existing_named_overlay_row(
    revoked_as: str,
) -> None:
    world = _FakeMirrorAndOverlayWorld(
        credentials={
            REF_A: _cred_row(SLUG, REF_A),
            REF_OTHER: _cred_row(OTHER_SLUG, REF_OTHER),
        },
        overlay={
            (SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(SLUG, REF_A),
            (OTHER_SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(OTHER_SLUG, REF_OTHER),
        },
    )

    assert (
        await _runner(world).project_event(
            TOPIC_REVOKED,
            {"tenant_id": revoked_as, "api_key_ref": REF_A},
            _meta(),
        )
        is True
    )
    assert world.overlay[(SLUG, BYOK_ALL_TASK_TYPES)]["secret_ref"] is None
    assert world.overlay[(OTHER_SLUG, BYOK_ALL_TASK_TYPES)]["secret_ref"] == REF_OTHER


@pytest.mark.asyncio
async def test_async_revoke_without_mirror_keeps_exact_match_only() -> None:
    world = _FakeMirrorAndOverlayWorld(
        mirror=[],
        credentials={REF_A: _cred_row(SLUG, REF_A)},
        overlay={(SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(SLUG, REF_A)},
    )

    assert (
        await _runner(world).project_event(
            TOPIC_REVOKED,
            {"tenant_id": str(TENANT_UUID), "api_key_ref": REF_A},
            _meta(),
        )
        is True
    )
    assert world.overlay[(SLUG, BYOK_ALL_TASK_TYPES)]["secret_ref"] == REF_A


def test_resolve_tenant_overlay_reads_existing_named_row_for_uuid_caller() -> None:
    world = _FakeMirrorAndOverlayWorld(
        credentials={
            REF_A: _cred_row(SLUG, REF_A, model="named/model"),
            REF_OTHER: _cred_row(OTHER_SLUG, REF_OTHER, model="other/model"),
        },
        overlay={
            (SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(SLUG, REF_A, model="named/model"),
            (OTHER_SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(
                OTHER_SLUG, REF_OTHER, model="other/model"
            ),
        },
    )

    resolved = resolve_tenant_overlay(
        world, tenant_id=str(TENANT_UUID), task_type="code_generation"
    )
    assert resolved is not None
    assert resolved.tenant_id == str(TENANT_UUID)
    assert resolved.secret_ref == REF_A
    assert resolved.model_name == "named/model"

    decision = delta(
        ModelDelegationRequest(
            correlation_id=uuid4(),
            prompt="write a function that returns 4",
            task_type="code_generation",
            emitted_at=USED_AT,
            tenant_id=str(TENANT_UUID),
        ),
        tenant_overlay=resolved,
    )
    assert decision.cost_tier == "tenant_byok"
    assert decision.api_key_ref == REF_A


def test_resolve_tenant_overlay_slug_caller_reads_uuid_row_through_delta() -> None:
    world = _FakeMirrorAndOverlayWorld(
        credentials={
            REF_A: _cred_row(str(TENANT_UUID), REF_A, model="uuid/model"),
            REF_OTHER: _cred_row(str(OTHER_UUID), REF_OTHER, model="other/model"),
        },
        overlay={
            (str(TENANT_UUID), BYOK_ALL_TASK_TYPES): _overlay_row(
                str(TENANT_UUID), REF_A, model="uuid/model"
            ),
            (str(OTHER_UUID), BYOK_ALL_TASK_TYPES): _overlay_row(
                str(OTHER_UUID), REF_OTHER, model="other/model"
            ),
        },
    )

    resolved = resolve_tenant_overlay(
        world, tenant_id=SLUG, task_type="code_generation"
    )
    assert resolved is not None
    assert resolved.tenant_id == SLUG
    assert resolved.secret_ref == REF_A
    assert resolved.model_name == "uuid/model"

    decision = delta(
        ModelDelegationRequest(
            correlation_id=uuid4(),
            prompt="write a function that returns 4",
            task_type="code_generation",
            emitted_at=USED_AT,
            tenant_id=SLUG,
        ),
        tenant_overlay=resolved,
    )
    assert decision.cost_tier == "tenant_byok"
    assert decision.api_key_ref == REF_A


def test_resolve_tenant_overlay_exact_slug_task_wins_over_uuid_wildcard() -> None:
    ref_uuid = f"cred_{SLUG}_{PROVIDER}_dddd4444"
    world = _FakeMirrorAndOverlayWorld(
        credentials={
            REF_A: _cred_row(SLUG, REF_A, model="slug/exact"),
            ref_uuid: _cred_row(str(TENANT_UUID), ref_uuid, model="uuid/wildcard"),
        },
        overlay={
            (SLUG, "code_generation"): _overlay_row(
                SLUG, REF_A, model="slug/exact", task_type="code_generation"
            ),
            (str(TENANT_UUID), BYOK_ALL_TASK_TYPES): _overlay_row(
                str(TENANT_UUID), ref_uuid, model="uuid/wildcard"
            ),
        },
    )

    resolved = resolve_tenant_overlay(
        world, tenant_id=str(TENANT_UUID), task_type="code_generation"
    )
    assert resolved is not None
    assert resolved.tenant_id == str(TENANT_UUID)
    assert resolved.secret_ref == REF_A
    assert resolved.model_name == "slug/exact"

    decision = delta(
        ModelDelegationRequest(
            correlation_id=uuid4(),
            prompt="write a function that returns 4",
            task_type="code_generation",
            emitted_at=USED_AT,
            tenant_id=str(TENANT_UUID),
        ),
        tenant_overlay=resolved,
    )
    assert decision.cost_tier == "tenant_byok"
    assert decision.api_key_ref == REF_A


def test_resolve_tenant_overlay_prefers_uuid_row_over_stale_named_row() -> None:
    ref_new = f"cred_{SLUG}_{PROVIDER}_cccc3333"
    world = _FakeMirrorAndOverlayWorld(
        credentials={
            REF_A: _cred_row(SLUG, REF_A, model="stale/named"),
            ref_new: _cred_row(str(TENANT_UUID), ref_new, model="fresh/uuid"),
        },
        overlay={
            (SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(SLUG, REF_A, model="stale/named"),
            (str(TENANT_UUID), BYOK_ALL_TASK_TYPES): _overlay_row(
                str(TENANT_UUID), ref_new, model="fresh/uuid"
            ),
        },
    )

    resolved = resolve_tenant_overlay(
        world, tenant_id=str(TENANT_UUID), task_type="code_generation"
    )
    assert resolved is not None
    assert resolved.secret_ref == ref_new
    assert resolved.model_name == "fresh/uuid"


@pytest.mark.parametrize(
    "mirror",
    [
        [],
        [(SLUG, TENANT_UUID), (OTHER_SLUG, TENANT_UUID)],
    ],
    ids=["missing", "ambiguous"],
)
def test_resolve_tenant_overlay_keeps_exact_read_without_unique_mirror(
    mirror: list[tuple[str, UUID]],
) -> None:
    world = _FakeMirrorAndOverlayWorld(
        mirror=mirror,
        credentials={REF_A: _cred_row(SLUG, REF_A)},
        overlay={(SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(SLUG, REF_A)},
    )

    assert (
        resolve_tenant_overlay(
            world, tenant_id=str(TENANT_UUID), task_type="code_generation"
        )
        is None
    )


@pytest.mark.asyncio
async def test_project_last_used_updates_existing_named_credential_row() -> None:
    world = _FakeMirrorAndOverlayWorld(
        credentials={
            REF_A: _cred_row(SLUG, REF_A),
            REF_OTHER: _cred_row(OTHER_SLUG, REF_OTHER),
        },
    )

    assert (
        await _runner(world).project_event(
            DELEGATE_SKILL_COMPLETED_TOPIC_V1,
            {
                "tenant_id": str(TENANT_UUID),
                "secret_ref": REF_A,
                "emitted_at": USED_AT.isoformat(),
                "correlation_id": "corr-omn21819-last-used",
            },
            _meta(),
        )
        is True
    )
    assert world.credentials[REF_A]["last_used_at"] == USED_AT
    assert world.credentials[REF_OTHER]["last_used_at"] is None


@pytest.mark.asyncio
async def test_async_revoke_other_tenant_does_not_blank_named_overlay_row() -> None:
    world = _FakeMirrorAndOverlayWorld(
        credentials={REF_A: _cred_row(SLUG, REF_A)},
        overlay={(SLUG, BYOK_ALL_TASK_TYPES): _overlay_row(SLUG, REF_A)},
    )

    assert (
        await _runner(world).project_event(
            TOPIC_REVOKED,
            {"tenant_id": str(OTHER_UUID), "api_key_ref": REF_A},
            _meta(),
        )
        is True
    )
    assert world.overlay[(SLUG, BYOK_ALL_TASK_TYPES)]["secret_ref"] == REF_A


@pytest.mark.asyncio
async def test_project_last_used_other_tenant_does_not_update_named_credential() -> (
    None
):
    world = _FakeMirrorAndOverlayWorld(
        credentials={REF_A: _cred_row(SLUG, REF_A)},
    )

    assert (
        await _runner(world).project_event(
            DELEGATE_SKILL_COMPLETED_TOPIC_V1,
            {
                "tenant_id": str(OTHER_UUID),
                "secret_ref": REF_A,
                "emitted_at": USED_AT.isoformat(),
                "correlation_id": "corr-omn21819-other-tenant",
            },
            _meta(),
        )
        is True
    )
    assert world.credentials[REF_A]["last_used_at"] is None
