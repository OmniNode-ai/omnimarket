# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3: tenant A cannot read or write tenant B's rows through POST /v1/auth/provision, and the effective role is read.

Two users are provisioned through the mounted route into the SQL store (a statement-level stand-in of the ``tenants``
tables, so the tests run on every runner). Every statement a request of user A issues carries only A's ``sub`` or
tenant id, B's row is unchanged afterwards, and the same-tenant control (A reads and retries A's own tenant) passes. The
store reads its effective database role from inside the runtime (``SELECT ... current_user``) so the caller can tell
whether row-level security can bind this connection at all.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from omnimarket.nodes.node_auth_provision_effect.handlers import (
    auth_provision_postgres as pg,
)
from omnimarket.nodes.node_auth_provision_effect.handlers.auth_provision_postgres import (
    AuthProvisionPostgres,
)
from tests.nodes.node_auth_provision_effect.fakes import FakeClaims, FakePatcher
from tests.nodes.tenant_read_support import client_for, mounted_factory

pytestmark = pytest.mark.unit
NODE = "node_auth_provision_effect"
ALICE = {"sub": "kc-alice", "email": "alice@example.invalid"}
BOB = {"sub": "kc-bob", "email": "bob@example.invalid"}
CLAIMS = {"alice": ALICE, "bob": BOB}


class _Connection:
    """Statement-level stand-in: ``tenants`` keyed by ``sub``; records every statement and its arguments."""

    def __init__(self, role: dict[str, Any]) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self.role = role

    def transaction(self) -> _Connection:
        return self

    async def __aenter__(self) -> _Connection:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def acquire(self) -> _Connection:
        return self

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            key: row[key]
            for key in (
                "tenant_id",
                "tenant_slug",
                "provisioning_state",
                "kc_patch_attempt_count",
            )
        }

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self.statements.append((sql, args))
        if sql == pg._BY_SUB:
            row = self.rows.get(args[0])
            return None if row is None else self._public(row)
        if sql == pg._SLUG_TAKEN:
            taken = any(r["tenant_slug"] == args[0] for r in self.rows.values())
            return {"?column?": 1} if taken else None
        if sql == pg._INSERT:
            slug, _email, sub = args
            if sub in self.rows:
                return None
            row = {
                "tenant_id": uuid.uuid4(),
                "tenant_slug": slug,
                "provisioning_state": "NEEDS_KC_PATCH",
                "kc_patch_attempt_count": 0,
                "name": slug,
                "created_at": datetime(2026, 1, 1, tzinfo=UTC),
                "sub": sub,
            }
            self.rows[sub] = row
            return {**self._public(row), "name": slug, "created_at": row["created_at"]}
        if sql == pg._DEFAULT_PLAN:
            return {"code": "free"}
        if sql == pg._EFFECTIVE_ROLE:
            return self.role
        raise AssertionError(f"unexpected statement {sql!r}")

    async def execute(self, sql: str, *args: Any) -> str:
        self.statements.append((sql, args))
        if sql in (pg._PATCH_OK, pg._PATCH_FAILED, pg._MARK_FAILED):
            tenant_id = args[0]
            row = next(r for r in self.rows.values() if r["tenant_id"] == tenant_id)
            if sql == pg._PATCH_OK:
                row["provisioning_state"] = "active"
            row["kc_patch_attempt_count"] += 1
        return "OK"

    fetchval = None


def _store(
    role: dict[str, Any] | None = None,
) -> tuple[AuthProvisionPostgres, _Connection]:
    connection = _Connection(
        role
        or {"role_name": "svc_runtime", "is_superuser": False, "bypasses_rls": False}
    )
    return AuthProvisionPostgres(pool=cast(Any, connection)), connection


async def _post(store: AuthProvisionPostgres, who: str) -> Any:
    app = mounted_factory(NODE)(
        verifier=FakeClaims(CLAIMS), store=store, patcher=FakePatcher()
    )
    async with client_for(app) as client:
        return await client.post(
            "/v1/auth/provision", headers={"authorization": f"Bearer {who}"}
        )


def _snapshot(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "created_at"}


async def test_tenant_a_requests_never_touch_tenant_b_rows() -> None:
    store, connection = _store()
    bob = (await _post(store, "bob")).json()
    bob_row = _snapshot(connection.rows["kc-bob"])
    mark = len(connection.statements)

    alice = (await _post(store, "alice")).json()

    assert alice["tenant_id"] != bob["tenant_id"]
    assert bob["tenant_id"] not in str(alice)
    assert _snapshot(connection.rows["kc-bob"]) == bob_row
    bob_tenant_id = uuid.UUID(bob["tenant_id"])
    for sql, args in connection.statements[mark:]:
        assert "kc-bob" not in args, sql
        assert bob_tenant_id not in args, sql


async def test_same_tenant_control_returns_the_callers_own_tenant() -> None:
    store, connection = _store()
    first = (await _post(store, "alice")).json()
    again = await _post(store, "alice")
    assert again.status_code == 200
    assert again.json()["tenant_id"] == first["tenant_id"]
    assert len(connection.rows) == 1


async def test_the_effective_role_is_read_from_inside_the_runtime() -> None:
    store, connection = _store()
    role = await store.effective_role()
    assert role.role_name == "svc_runtime"
    assert role.enforces_row_level_security is True
    assert [s for s, _ in connection.statements] == [pg._EFFECTIVE_ROLE]


@pytest.mark.parametrize(
    ("superuser", "bypass"), [(True, False), (False, True), (True, True)]
)
async def test_a_role_that_bypasses_row_level_security_is_reported(
    superuser: bool, bypass: bool
) -> None:
    store, _ = _store(
        {"role_name": "owner", "is_superuser": superuser, "bypasses_rls": bypass}
    )
    assert (await store.effective_role()).enforces_row_level_security is False
