# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Key slot and revision on real Postgres, through to key use (OMN-26992 AC16).

The writer publishes each key with its slot and the revision it committed for
that slot; this projection stores them; the selector picks each slot's newest
revision. Failure modes, each with a test below:

  K1  migration 0011 did not add the columns, so the registered event fails on
      a real database while the selector's unit tests pass;
  K2  the end-to-end chain: a customer replaces a key under a new name, the old
      key's revocation has not arrived, and key use must already pick the new
      key from the rows this projection actually wrote;
  K3  a re-delivery of the registered event without the fields drops the
      revision, and the replaced key comes back into the pool;
  K4  a replay of the compacted credential-state topic (OMN-21217) drops the
      fields, so a rebuilt registry pools the replaced key again;
  K5  a writer that sends no revision (an older build) still lands its key with
      NULL fields, chosen as before.

The database is the one the real-Postgres write-path suite provisions from its
INTEGRATION_POSTGRES_* settings; like that suite, these skip when no database
is reachable.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    TENANT_CREDENTIALS_TABLE,
    _select_pool_secret_ref,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn16316_real_postgres_tenant_credentials_write_path import (
    LOCAL_INSTALL_TENANT,
    TOPIC_REGISTERED,
    _local_registered,
    _meta,
    _provisioned_runner,
)

_STATE_TOPIC = "onex.evt.omnimarket.tenant-credential-state.v1"
_SLOT = "provider"


async def _row(admin_conn: asyncpg.Connection, ref: str) -> dict[str, Any]:
    row = await admin_conn.fetchrow(
        "SELECT * FROM tenant_inference_credentials WHERE api_key_ref = $1", ref
    )
    assert row is not None
    return dict(row)


class _StoredRows:
    """The selector's catalog read, answered from rows the projection wrote."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def query(
        self, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        if table != TENANT_CREDENTIALS_TABLE:
            return []
        return [
            r
            for r in self._rows
            if all(r.get(k) == v for k, v in (filters or {}).items())
        ]


async def _chosen(admin_conn: asyncpg.Connection) -> set[str | None]:
    rows = [
        dict(r)
        for r in await admin_conn.fetch(
            "SELECT * FROM tenant_inference_credentials WHERE tenant_id = $1",
            LOCAL_INSTALL_TENANT,
        )
    ]
    return {
        _select_pool_secret_ref(
            _StoredRows(rows),
            tenant_id=LOCAL_INSTALL_TENANT,
            provider="openrouter",
            overlay_secret_ref=None,
            selector_key=f"corr-{n}",
            now=datetime.now(UTC),
        )
        for n in range(32)
    }


async def _register(runner: Any, ref: str, **extra: Any) -> None:
    assert await runner.project_event(
        TOPIC_REGISTERED, _local_registered(ref, **extra), _meta(ref, TOPIC_REGISTERED)
    )


@pytest.mark.integration
async def test_k1_slot_and_revision_are_stored() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        ref = f"cred_localinstall_openrouter_{uuid4().hex}"
        await _register(runner, ref, key_slot=_SLOT, winner_revision=3)
        row = await _row(admin_conn, ref)
        assert (row["key_slot"], row["member_id"], row["winner_revision"]) == (
            _SLOT,
            None,
            3,
        )


@pytest.mark.integration
async def test_k2_key_use_picks_the_replacement_before_the_old_key_is_revoked() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        old = f"cred_localinstall_openrouter_{uuid4().hex}"
        new = f"cred_localinstall_openrouter_{uuid4().hex}"
        await _register(runner, old, name="first", key_slot=_SLOT, winner_revision=1)
        await _register(runner, new, name="renamed", key_slot=_SLOT, winner_revision=2)
        assert await _chosen(admin_conn) == {new}


@pytest.mark.integration
async def test_k3_a_redelivery_without_the_fields_keeps_the_revision() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        old = f"cred_localinstall_openrouter_{uuid4().hex}"
        new = f"cred_localinstall_openrouter_{uuid4().hex}"
        await _register(runner, old, name="first", key_slot=_SLOT, winner_revision=1)
        await _register(runner, new, name="renamed", key_slot=_SLOT, winner_revision=2)
        await _register(runner, new, name="renamed")
        assert (await _row(admin_conn, new))["winner_revision"] == 2
        assert await _chosen(admin_conn) == {new}


@pytest.mark.integration
async def test_k4_a_state_topic_replay_keeps_the_slot_and_revision() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        ref = f"cred_localinstall_openrouter_{uuid4().hex}"
        state_row = {
            "api_key_ref": ref,
            "tenant_id": LOCAL_INSTALL_TENANT,
            "name": "renamed",
            "provider": "openrouter",
            "created_at": datetime.now(UTC).isoformat(),
            "models": ["openai/gpt-4o-mini"],
            "version": 1,
            "key_slot": _SLOT,
            "member_id": None,
            "winner_revision": 2,
        }
        assert await runner.project_event(
            _STATE_TOPIC,
            {"op": "upsert", "row": state_row},
            MessageMeta(partition=0, offset=0, fallback_id=ref, topic=_STATE_TOPIC),
        )
        row = await _row(admin_conn, ref)
        assert (row["key_slot"], row["winner_revision"]) == (_SLOT, 2)


@pytest.mark.integration
async def test_k5_a_key_from_a_writer_without_revisions_is_chosen_as_before() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        a = f"cred_localinstall_openrouter_{uuid4().hex}"
        b = f"cred_localinstall_openrouter_{uuid4().hex}"
        await _register(runner, a, name="first")
        await _register(runner, b, name="second")
        row = await _row(admin_conn, a)
        assert (row["key_slot"], row["winner_revision"]) == (None, None)
        assert await _chosen(admin_conn) == {a, b}
