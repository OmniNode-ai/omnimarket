# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26623 AC9: a cloud run counts in the weekly delegation quality view.

Read on dev 2026-12-20 ~15:25Z: the hosted dashboard's quality-weekly row for a
tenant with 29 cloud runs served total_runs 0 and no cells. A cloud run's
terminal is the canonical delegation-completed / delegation-failed event; the
projection converts it to the task-delegated shape and writes the row through
``project()``, which never set ``attempt_history``. The weekly view keeps only
rows whose attempt history is a non-empty array, so every cloud run was dropped.

Failure modes, each a test below:
  C1 an accepted single-rung cloud run writes no history (the dev bug), or the
     wrong values: the stored rung must name its model, first_try, gate passed
     and no failure class, and the view must count one run and one first-try pass
  C2 a run that climbed to another model is not counted as moved, or its first
     rung is counted as a pass
  C3 a terminal whose escalation history is empty or missing invents a history
     (a guessed pass): it must stay uncounted
  C4 a completed and a failed terminal for the same run count it twice, or the
     second write erases the first history
  C5 a canonical terminal replaces a history another writer already stored
     (the local delegate-skill terminal's own ladder)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from omnibase_core.enums.enum_credential_source import EnumCredentialSource
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)

from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_escalation_attempt import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
    ModelDelegationEscalationAttempt,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    TABLE,
    HandlerProjectionDelegation,
)
from omnimarket.projection.sqlite_database import (
    SqliteDatabaseAdapter,
    reconcile_existing_store,
)
from tests.projection.test_omn26623_delegation_quality_weekly import _served

pytestmark = pytest.mark.unit

_TENANT = "0af28cd0-0654-42e0-a050-358ee8240940"
_COMPLETED = "onex.evt.omnibase-infra.delegation-completed.v1"
_FAILED = "onex.evt.omnibase-infra.delegation-failed.v1"
_OPENROUTER = "https://openrouter.ai/api/v1/chat/completions"
_RUN = UUID("70e8cf29-e4f7-47a9-b035-35f9194469a8")
_OTHER_RUN = UUID("9f60fd85-38a3-481c-8528-43259022bd2e")


def _rung(
    model: str, decision: str, failure_class: str | None = None
) -> dict[str, object]:
    """One escalation rung exactly as the orchestrator records it."""
    accepted = decision == "accept"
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
        failure_class=failure_class,
        acceptance_decision=EnumDelegationAcceptanceDecision(decision),
        acceptance_reason=(
            EnumDelegationAcceptanceReason.QUALITY_BAR_MET
            if accepted
            else EnumDelegationAcceptanceReason.SCORE_BELOW_REQUIRED_BAR
        ),
    ).model_dump(mode="json")


def _terminal(
    rungs: tuple[dict[str, object], ...],
    *,
    passed: bool = True,
    run: UUID = _RUN,
    model: str = "vendor-a/model-small",
) -> dict[str, object]:
    """A customer-key cloud terminal as the orchestrator's result model dumps it."""
    return ModelDelegationResult(
        correlation_id=run,
        task_type="summarization",
        model_used=model,
        endpoint_url=_OPENROUTER,
        route="byok-openrouter",
        provider="openrouter",
        credential_source=EnumCredentialSource.CUSTOMER_KEY,
        content="answer",
        quality_passed=passed,
        quality_score=1.0 if passed else 0.0,
        latency_ms=8300,
        prompt_tokens=120,
        completion_tokens=80,
        total_tokens=200,
        fallback_to_claude=False,
        cumulative_attempt_cost=0.0,
        final_attempt_cost=0.0,
        cost_tier_name="tenant_overlay",
        tenant_id=_TENANT,
        escalation_history=rungs,
    ).model_dump(mode="json")


def _register_tenant(path: Path) -> None:
    """The local registry relation the delegation writer reads but does not create."""
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS tenant_registry_mirror (tenant_slug TEXT NOT NULL UNIQUE, "
            "tenant_uuid TEXT NOT NULL, display_name TEXT, status TEXT NOT NULL, "
            "registry_created_at TEXT, observed_at TEXT NOT NULL, source_event_id TEXT)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO tenant_registry_mirror (tenant_slug, tenant_uuid, status, observed_at) "
            "VALUES ('cloud-tenant', ?, 'active', '2026-12-20T00:00:00+00:00')",
            (_TENANT,),
        )


def _project(
    path: Path, *events: tuple[str, dict[str, object]]
) -> SqliteDatabaseAdapter:
    db = SqliteDatabaseAdapter(path)
    _register_tenant(path)
    handler = HandlerProjectionDelegation()
    for event_type, payload in events:
        handler.handle({**payload, "_db": db, "_event_type": event_type})
    reconcile_existing_store(path)
    return db


def _history(db: SqliteDatabaseAdapter) -> list[dict[str, Any]]:
    rows = db.query(TABLE, {"correlation_id": str(_RUN)})
    assert len(rows) == 1
    raw = rows[0].get("attempt_history")
    if raw in (None, ""):
        return []
    return list(json.loads(raw) if isinstance(raw, str) else raw)


def _totals(path: Path) -> tuple[int, int, int]:
    cells = _served(path)
    return (
        sum(int(c["runs"]) for c in cells),
        sum(int(c["first_try_passes"]) for c in cells),
        sum(int(c["moved_down_chain"]) for c in cells),
    )


def test_c1_accepted_cloud_run_is_counted_with_its_rung(tmp_path: Path) -> None:
    path = tmp_path / "delegation.sqlite"
    db = _project(
        path, (_COMPLETED, _terminal((_rung("vendor-a/model-small", "accept"),)))
    )
    history = _history(db)
    assert len(history) == 1
    rung = history[0]
    assert rung["model_id"] == "vendor-a/model-small"
    assert rung["attempt_kind"] == "first_try"
    assert rung["quality_gate_passed"] is True
    assert rung["failure_class"] is None
    assert rung["tier"] == "tenant_overlay"
    assert rung["backend_id"] == "byok-openrouter"
    assert _totals(path) == (1, 1, 0)


def test_c2_climb_to_another_model_is_moved_not_a_first_try_pass(
    tmp_path: Path,
) -> None:
    path = tmp_path / "delegation.sqlite"
    rungs = (
        _rung("vendor-a/model-small", "climb", failure_class="quality_gate_refused"),
        _rung("vendor-b/model-lite", "accept"),
    )
    db = _project(path, (_COMPLETED, _terminal(rungs, model="vendor-b/model-lite")))
    history = _history(db)
    assert [r["model_id"] for r in history] == [
        "vendor-a/model-small",
        "vendor-b/model-lite",
    ]
    assert [r["attempt_kind"] for r in history] == ["first_try", "whole_escalation"]
    assert history[1]["parent_attempt_id"] == history[0]["attempt_id"]
    assert [r["quality_gate_passed"] for r in history] == [False, True]
    assert history[0]["failure_class"] == "quality_gate_refused"
    assert _totals(path) == (1, 0, 1)


@pytest.mark.parametrize("variant", ["empty", "missing"])
def test_c3_no_escalation_history_writes_no_history(
    tmp_path: Path, variant: str
) -> None:
    path = tmp_path / "delegation.sqlite"
    payload = _terminal(())
    if variant == "missing":
        payload.pop("escalation_history", None)
    # A second, accepted run makes the store carry the view's columns, so the read
    # below is a real count and not a missing view: only that run is counted.
    other = _terminal((_rung("vendor-a/model-small", "accept"),), run=_OTHER_RUN)
    db = _project(path, (_COMPLETED, payload), (_COMPLETED, other))
    assert _history(db) == []
    assert _totals(path) == (1, 1, 0)


def test_c4_completed_and_failed_for_one_run_count_it_once(tmp_path: Path) -> None:
    path = tmp_path / "delegation.sqlite"
    completed = _terminal((_rung("vendor-a/model-small", "accept"),))
    failed = _terminal((), passed=False)
    db = _project(path, (_COMPLETED, completed), (_FAILED, failed))
    assert [r["model_id"] for r in _history(db)] == ["vendor-a/model-small"]
    runs, _, _ = _totals(path)
    assert runs == 1


def test_c5_a_stored_history_is_never_replaced(tmp_path: Path) -> None:
    path = tmp_path / "delegation.sqlite"
    db = _project(
        path, (_COMPLETED, _terminal((_rung("vendor-a/model-small", "accept"),)))
    )
    stored = _history(db)
    rungs = (
        _rung("vendor-c/model-x", "climb", failure_class="timeout"),
        _rung("vendor-b/model-lite", "accept"),
    )
    db = _project(path, (_COMPLETED, _terminal(rungs, model="vendor-b/model-lite")))
    assert _history(db) == stored
