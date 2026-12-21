# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26623 AC9 on the writer dev runs: real Postgres, the async canonical path.

The cloud runtime projects a run's canonical terminal through
``DelegationProjectionRunner._project_delegation_terminal_result`` (asyncpg), not
the SQLite handler. Before AC9 that path never wrote ``attempt_history``, so
migration 0070's ``projection_delegation_quality_weekly`` (which keeps only rows
whose attempt history is a non-empty array) counted no cloud run: dev served
total_runs 0 for a tenant with 29 cloud runs (read 2026-12-20 ~15:25Z).

Failure modes, each a test below:
  P1 a canonical terminal that climbed one rung and then accepted writes no
     history (the dev bug), the wrong rung kinds, or a JSONB the view cannot
     read: the view must count one run, moved down the chain, no first-try pass
  P2 a later canonical terminal for the same run replaces a history already
     stored (the local delegate-skill ladder, or an earlier terminal); the
     later write must land (its score changes) while the ladder stays
  P3 a rung carrying a non-finite number (Postgres refuses NaN/Infinity in
     JSONB) drops the whole event instead of only the derived history
  P4 a ladder another writer stored (not derived, read back from JSONB as a
     string) is replaced by a later canonical terminal's derived history

Skips, never errors, without ``INTEGRATION_POSTGRES_*``, like the module whose
harness it reuses.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_escalation_attempt import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
    ModelDelegationEscalationAttempt,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _provisioned_runner,
    _real_delegation_completed_payload,
)
from tests.test_omn19559_terminal_precedence_real_postgres import _skill_timeout

_BETA_TENANT = UUID("91c74442-1233-4c97-b191-911a10346fdf")


def _rung(model: str, decision: EnumDelegationAcceptanceDecision) -> dict[str, object]:
    """One escalation rung exactly as the orchestrator records it."""
    accepted = decision is EnumDelegationAcceptanceDecision.ACCEPT
    return ModelDelegationEscalationAttempt(
        tier_name="tenant_overlay",
        model_used=model,
        quality_score=0.9 if accepted else 0.3,
        prompt_tokens=120,
        completion_tokens=80,
        latency_ms=900,
        fallback_recommended=not accepted,
        attempted_at=datetime(2026, 12, 20, 10, 31, tzinfo=UTC),
        backend_ref="byok-openrouter",
        acceptance_decision=decision,
        acceptance_reason=(
            EnumDelegationAcceptanceReason.QUALITY_BAR_MET
            if accepted
            else EnumDelegationAcceptanceReason.SCORE_BELOW_REQUIRED_BAR
        ),
    ).model_dump(mode="json")


def _climbed_then_accepted(correlation_id: str) -> dict[str, object]:
    data = _real_delegation_completed_payload(
        correlation_id=correlation_id, tenant_id="beta-business-proof"
    )
    data["escalation_history"] = [
        _rung("first-rung/model", EnumDelegationAcceptanceDecision.CLIMB),
        _rung("second-rung/model", EnumDelegationAcceptanceDecision.ACCEPT),
    ]
    return data


def _history(value: object) -> list[dict[str, object]]:
    return json.loads(value) if isinstance(value, str) else list(value or [])


@pytest.mark.integration
class TestCanonicalTerminalAttemptHistoryRealPostgres:
    async def test_climbed_run_is_counted_by_the_weekly_view(self) -> None:
        """P1: the dev bug, on the real asyncpg writer and the real 0070 view."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)

            ok = await runner.project_event(
                runner._topic_delegation_completed,
                _climbed_then_accepted(correlation_id),
                meta,
            )

            assert ok is True
            stored = await admin_conn.fetchval(
                "SELECT attempt_history FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            history = _history(stored)
            assert [r["model_id"] for r in history] == [
                "first-rung/model",
                "second-rung/model",
            ]
            assert [r["attempt_kind"] for r in history] == [
                "first_try",
                "whole_escalation",
            ]
            assert [r["quality_gate_passed"] for r in history] == [False, True]
            assert history[1]["parent_attempt_id"] == history[0]["attempt_id"]
            weekly = await admin_conn.fetchrow(
                "SELECT total_runs, cells FROM projection_delegation_quality_weekly "
                "WHERE tenant_id = $1",
                _BETA_TENANT,
            )
            assert weekly is not None
            assert weekly["total_runs"] == 1
            (cell,) = _history(weekly["cells"])
            assert (
                cell["runs"],
                cell["first_try_passes"],
                cell["moved_down_chain"],
            ) == (
                1,
                0,
                1,
            )

    async def test_a_stored_history_is_never_replaced(self) -> None:
        """P2: a later canonical terminal leaves the stored ladder as it was."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            meta = MessageMeta(partition=0, offset=0, fallback_id=correlation_id)
            assert await runner.project_event(
                runner._topic_delegation_completed,
                _climbed_then_accepted(correlation_id),
                meta,
            )
            first = _history(
                await admin_conn.fetchval(
                    "SELECT attempt_history FROM delegation_events "
                    "WHERE correlation_id = $1",
                    correlation_id,
                )
            )
            single = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            single["quality_score"] = 0.42
            single["escalation_history"] = [
                _rung("other/model", EnumDelegationAcceptanceDecision.ACCEPT)
            ]

            assert await runner.project_event(
                runner._topic_delegation_completed,
                single,
                MessageMeta(partition=0, offset=1, fallback_id=correlation_id),
            )

            after = _history(
                await admin_conn.fetchval(
                    "SELECT attempt_history FROM delegation_events "
                    "WHERE correlation_id = $1",
                    correlation_id,
                )
            )
            assert len(first) == 2
            assert after == first
            score = await admin_conn.fetchval(
                "SELECT actual_score FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert score is not None
            assert abs(float(score) - 0.42) < 1e-9, "the second write must have landed"

    async def test_a_non_finite_rung_still_projects_the_run(self) -> None:
        """P3: the run is stored without a derived history, never dropped."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            data = _climbed_then_accepted(correlation_id)
            rungs = list(data["escalation_history"])
            rungs[0] = {**rungs[0], "cost_usd": float("inf")}
            data["escalation_history"] = rungs

            ok = await runner.project_event(
                runner._topic_delegation_completed,
                data,
                MessageMeta(partition=0, offset=0, fallback_id=correlation_id),
            )

            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT attempt_history FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the event must still project"
            assert _history(row["attempt_history"]) == []

    async def test_a_ladder_another_writer_stored_is_kept(self) -> None:
        """P4: the local delegate-skill ladder survives a later canonical terminal."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            bare = _real_delegation_completed_payload(
                correlation_id=correlation_id, tenant_id="beta-business-proof"
            )
            bare["escalation_history"] = []
            assert await runner.project_event(
                runner._topic_delegation_completed,
                bare,
                MessageMeta(partition=0, offset=0, fallback_id=correlation_id),
            )
            ladder = [
                ModelDelegateSkillAttemptRecord(
                    tier="local",
                    backend_id="local-backend",
                    model_id="local/model",
                    quality_gate_passed=True,
                    attempt_id=uuid4(),
                ).model_dump(mode="json")
            ]
            await admin_conn.execute(
                "UPDATE delegation_events SET attempt_history = $1::jsonb "
                "WHERE correlation_id = $2",
                json.dumps(ladder),
                correlation_id,
            )

            assert await runner.project_event(
                runner._topic_delegation_completed,
                _climbed_then_accepted(correlation_id),
                MessageMeta(partition=0, offset=1, fallback_id=correlation_id),
            )

            after = _history(
                await admin_conn.fetchval(
                    "SELECT attempt_history FROM delegation_events "
                    "WHERE correlation_id = $1",
                    correlation_id,
                )
            )
            assert after == ladder

    async def test_a_derived_history_does_not_outrank_a_handler_timeout(self) -> None:
        """P5: the derived rungs count the run but are not provider evidence (OMN-19559)."""
        async with _provisioned_runner() as (runner, admin_conn, _schema):
            correlation_id = str(uuid4())
            assert await runner.project_event(
                runner._topic_delegation_completed,
                _climbed_then_accepted(correlation_id),
                MessageMeta(partition=0, offset=0, fallback_id=correlation_id),
            )
            derived = _history(
                await admin_conn.fetchval(
                    "SELECT attempt_history FROM delegation_events "
                    "WHERE correlation_id = $1",
                    correlation_id,
                )
            )
            assert [r["quality_gate_passed"] for r in derived] == [False, True]

            assert await runner.project_event(
                runner._topic_delegate_skill_failed,
                _skill_timeout(correlation_id),
                MessageMeta(partition=0, offset=1, fallback_id=correlation_id),
            )

            row = await admin_conn.fetchrow(
                "SELECT terminal_ok, terminal_failure_cause, operational_outcome "
                "FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None
            assert row["terminal_ok"] is False
            assert row["terminal_failure_cause"] == "timeout"
            assert row["operational_outcome"] == "timeout"
