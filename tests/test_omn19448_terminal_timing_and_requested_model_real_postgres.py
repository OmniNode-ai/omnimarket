# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19448 AC2: apply 0058 and read real terminal requested model and timings.

Real-Postgres twin of the timing/requested-model unit tests, using the live
migration set and DelegationProjectionRunner.project_event(). The database is
the INTEGRATION_POSTGRES_* one CI configures; the module skips without a
configured, reachable server.
"""

from __future__ import annotations

import pytest

from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _MIGRATIONS_DIR,
    _provisioned_runner,
)
from tests.test_omn18928_terminal_outcome_projection_real_postgres import (
    _TENANT,
    _quota_terminal,
    _wire,
)
from tests.unit.delegation.test_terminal_timing_and_requested_model_omn19448 import (
    _timed_skill_terminal,
)

_SELECT = (
    "SELECT requested_model, queue_wait_ms, execution_ms FROM delegation_events "
    "WHERE correlation_id = $1"
)
_MIGRATION = _MIGRATIONS_DIR / "0058_delegation_events_requested_model_and_timing.sql"


@pytest.mark.integration
@pytest.mark.parametrize("path", ["skill", "canonical"])
@pytest.mark.parametrize("queue_wait_ms", [1234, 0])
async def test_terminal_stores_requested_model_and_timings_and_keeps_sparse_evidence(
    path: str, queue_wait_ms: int
) -> None:
    payload = (
        _timed_skill_terminal()
        if path == "skill"
        else {
            **_wire(_quota_terminal()),
            "requested_model": "first-requested-model",
            "execution_duration_ms": 567,
        }
    )
    payload["queue_wait_ms"] = queue_wait_ms
    if path == "skill":
        payload["tenant_id"] = _TENANT
    cid = str(payload["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        # Re-apply the migration to prove its idempotent shape on Postgres.
        await admin_conn.execute(_MIGRATION.read_text())
        topic = (
            runner._topic_delegate_skill_completed
            if path == "skill"
            else runner._topic_delegation_failed
        )
        assert await runner.project_event(
            topic, payload, MessageMeta(partition=0, offset=0, fallback_id=cid)
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["requested_model"] == "first-requested-model"
        assert row["queue_wait_ms"] == queue_wait_ms
        assert row["execution_ms"] == 567
        payload.pop("requested_model", None)
        payload.pop("queue_wait_ms")
        payload.pop("execution_duration_ms")
        if path == "skill":
            payload["attempts"] = []
        assert await runner.project_event(
            topic, payload, MessageMeta(partition=0, offset=1, fallback_id=cid)
        )
        assert await admin_conn.fetchrow(_SELECT, cid) == row


@pytest.mark.integration
async def test_unmeasured_terminal_and_pre_migration_row_read_nulls() -> None:
    payload = _wire(_quota_terminal())
    cid = str(payload["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        assert await runner.project_event(
            runner._topic_delegation_failed,
            payload,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        # OMN-27474 r6: a cloud terminal now measures its own queue wait and run time;
        # only the requested model stays unnamed.
        assert row["requested_model"] is None
        assert row["queue_wait_ms"] is None or row["queue_wait_ms"] >= 0
        assert row["execution_ms"] is None or row["execution_ms"] >= 0
        await admin_conn.execute(
            "ALTER TABLE delegation_events DROP COLUMN requested_model, "
            "DROP COLUMN queue_wait_ms, DROP COLUMN execution_ms"
        )
        await admin_conn.execute(_MIGRATION.read_text())
        # The columns were dropped and re-added, so the pre-migration row reads nulls.
        migrated = await admin_conn.fetchrow(_SELECT, cid)
        assert migrated is not None
        assert tuple(migrated.values()) == (None, None, None)


@pytest.mark.integration
async def test_failed_terminal_timed_at_zero_stores_no_measured_duration() -> None:
    """OMN-24615 AC8: execution_ms is the served run duration; a failed run that timed nothing stores NULL."""
    payload = {**_wire(_quota_terminal()), "execution_duration_ms": 0}
    assert payload.get("terminal_failure_cause")  # the fixture is a failed terminal
    cid = str(payload["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        assert await runner.project_event(
            runner._topic_delegation_failed,
            payload,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["execution_ms"] is None


@pytest.mark.integration
async def test_failed_skill_terminal_timed_at_zero_stores_no_measured_duration() -> (
    None
):
    """OMN-24615 AC8, the skill-terminal path: a failed run that timed nothing stores no execution_ms."""
    payload = _timed_skill_terminal()
    payload.update(
        tenant_id=_TENANT,
        quality_gate_passed=False,
        terminal_failure_cause="provider_error",
        execution_duration_ms=0,
    )
    cid = str(payload["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        assert await runner.project_event(
            runner._topic_delegate_skill_completed,
            payload,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["execution_ms"] is None


@pytest.mark.integration
async def test_failed_terminal_over_a_stored_zero_stores_no_measured_duration() -> None:
    """OMN-24615 AC8, the async merge: a failed terminal that times nothing inherits no stored 0 ms."""
    first = _timed_skill_terminal()
    first.update(tenant_id=_TENANT, execution_duration_ms=0)
    failed = _timed_skill_terminal()
    failed.update(
        tenant_id=_TENANT,
        correlation_id=first["correlation_id"],
        quality_gate_passed=False,
        terminal_failure_cause="provider_error",
    )
    del failed["execution_duration_ms"]
    cid = str(first["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        for offset, payload in enumerate((first, failed)):
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                payload,
                MessageMeta(partition=0, offset=offset, fallback_id=cid),
            )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["execution_ms"] is None


@pytest.mark.integration
async def test_completed_terminal_over_a_stored_zero_keeps_the_measured_zero() -> None:
    """OMN-24615 AC8, the control for the async merge: only a failed run loses a stored 0 ms."""
    first = _timed_skill_terminal()
    first.update(tenant_id=_TENANT, execution_duration_ms=0)
    again = _timed_skill_terminal()
    again.update(tenant_id=_TENANT, correlation_id=first["correlation_id"])
    del again["execution_duration_ms"]
    cid = str(first["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        for offset, payload in enumerate((first, again)):
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                payload,
                MessageMeta(partition=0, offset=offset, fallback_id=cid),
            )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["execution_ms"] == 0


@pytest.mark.integration
async def test_failed_terminal_over_a_measured_duration_keeps_it() -> None:
    """OMN-24615 AC8, the async merge: a failed terminal clears only a stored 0 ms, never a measured duration."""
    first = _timed_skill_terminal()
    first.update(tenant_id=_TENANT)  # execution_duration_ms 567
    failed = _timed_skill_terminal()
    failed.update(
        tenant_id=_TENANT,
        correlation_id=first["correlation_id"],
        quality_gate_passed=False,
        terminal_failure_cause="provider_error",
    )
    del failed["execution_duration_ms"]
    cid = str(first["correlation_id"])
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        for offset, payload in enumerate((first, failed)):
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                payload,
                MessageMeta(partition=0, offset=offset, fallback_id=cid),
            )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["execution_ms"] == 567
        # The second terminal was taken as the failure it is, so the kept duration is not a success's.
        assert await admin_conn.fetchval(
            "SELECT terminal_failure_cause FROM delegation_events WHERE correlation_id = $1",
            cid,
        )
