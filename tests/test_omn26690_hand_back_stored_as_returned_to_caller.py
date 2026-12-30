# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run handed back to Claude is stored ``returned_to_caller`` (OMN-26690).

The local port writes the ``delegation_events`` row from its own payload. That
payload named no ``terminal_failure_cause``, so the projection derived one from
the ladder and a ladder no rung passed read ``quality_gate_refused`` while the
receipt the caller read said ``returned_to_caller`` (the hand-back rule in
``handler_delegate_skill._response_from_result`` changes only the receipt).

AC1: a ladder where no rung passes stores ``returned_to_caller``.
AC2: a refusal that is not a hand-back still stores ``quality_gate_refused``.

The ``port_run`` tests send a run through the port's public ``dispatch`` with the
real gate; only the model answers and the choice of rungs are fixed. The other
tests hand the port a finished ladder, because ``dispatch`` stops at the first
rung that passes, so it cannot make a failed run that holds a passed rung.
Every row is written to a real SQLite file and read back with ``sqlite3``.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
    ladder_is_handed_back,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from tests.test_omn18889_call_site_end_to_end import _Effect, _install_ladder, _run

pytestmark = pytest.mark.unit


def _attempt(
    *, tier: str, passed: bool, decision: str, reason: str
) -> dict[str, object]:
    return {
        "tier": tier,
        "backend_id": f"backend-{tier}",
        "model_id": f"model-{tier}",
        "quality_gate_passed": passed,
        "quality_score": 0.43,
        "cost_usd": 0.0,
        "failure_class": None,
        "error_message": "",
        "acceptance_decision": decision,
        "acceptance_reason": reason,
        "acceptance_detail": "actual_score=0.430 required_bar=0.800",
        "input_tokens_measured": 120,
        "input_token_budget": 8000,
        "reasoning_preamble_rule": "no_boundary_found",
        "reasoning_preamble": "",
    }


def _store_row(tmp_path: Path, attempts: list[dict[str, object]]) -> dict[str, Any]:
    db_path = tmp_path / "delegation.sqlite"
    port = LocalDelegationDispatchPort(evidence_db_path=db_path)
    correlation_id = uuid4()
    port._project_evidence(
        correlation_id=correlation_id,
        task_type="document",
        endpoint_ref="local",
        model_id="model-local",
        result=ModelLlmDelegationCallResult(
            request_id="req-omn26690",
            success=False,
            content=None,
            tokens_in=11,
            tokens_out=22,
            latency_ms=33,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        ),
        prompt="the prompt",
        source_session_id=None,
        tenant_id="omninode",
        quality_passed=False,
        failure_message="WEAK_OUTPUT: below the bar",
        cost_usd=Decimal("0"),
        baseline_savings=None,
        escalation_count=max(len(attempts) - 1, 0),
        attempts=attempts,
        actual_score=0.43,
        required_bar=0.8,
    )
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        found = connection.execute(
            "SELECT * FROM delegation_events WHERE correlation_id = ?",
            (str(correlation_id),),
        ).fetchone()
    finally:
        connection.close()
    assert found is not None, "the evidence write produced no row"
    return dict(found)


def test_ac1_port_run_no_rung_passes_is_stored_returned_to_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate refuses both answers and the climb budget is spent."""
    _install_ladder(monkeypatch, max_escalations=1)
    effect = _Effect()
    response, row, ladder = _run(tmp_path, effect)

    assert effect.calls == ["local", "cheap_cloud"], "the run did not climb"
    assert response["status"] == "failed"
    assert [rung["quality_gate_passed"] for rung in ladder] == [False, False]
    assert row["terminal_ok"] == 0
    assert row["terminal_failure_cause"] == "returned_to_caller"


def test_ac2_port_run_control_a_timeout_is_not_a_hand_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No rung passed here either, but the run timed out, so it keeps that cause."""
    _install_ladder(monkeypatch, max_escalations=0)
    effect = _Effect(
        fail_tiers=frozenset({"local"}),
        failure_class=EnumDelegationFailureClass.TIMEOUT,
    )
    response, row, ladder = _run(tmp_path, effect)

    assert response["status"] == "failed"
    assert [rung["quality_gate_passed"] for rung in ladder] == [False]
    assert row["terminal_ok"] == 0
    assert row["terminal_failure_cause"] == "timeout"


def test_ac1_a_ladder_no_rung_passes_is_stored_returned_to_caller(
    tmp_path: Path,
) -> None:
    row = _store_row(
        tmp_path,
        [
            _attempt(
                tier="local",
                passed=False,
                decision="climb",
                reason="deterministic_floor_failed",
            ),
            _attempt(
                tier="cheap_cloud",
                passed=False,
                decision="climb",
                reason="deterministic_floor_failed",
            ),
        ],
    )
    assert row["terminal_failure_cause"] == "returned_to_caller"
    assert row["terminal_ok"] == 0


def test_ac2_control_a_rung_that_passed_its_gate_is_not_a_hand_back(
    tmp_path: Path,
) -> None:
    """A rung passed the gate, so the hand-back rule does not apply."""
    row = _store_row(
        tmp_path,
        [
            _attempt(
                tier="local",
                passed=False,
                decision="climb",
                reason="deterministic_floor_failed",
            ),
            _attempt(
                tier="cheap_cloud",
                passed=True,
                decision="accept",
                reason="quality_bar_met",
            ),
        ],
    )
    assert row["terminal_failure_cause"] == "quality_gate_refused"


def test_ac2_control_a_run_with_no_ladder_is_not_a_hand_back(tmp_path: Path) -> None:
    row = _store_row(tmp_path, [])
    assert row["terminal_failure_cause"] == "quality_gate_refused"


def _record(*, passed: bool) -> ModelDelegateSkillAttemptRecord:
    return ModelDelegateSkillAttemptRecord(
        tier="local",
        backend_id="backend-local",
        model_id="model-local",
        quality_gate_passed=passed,
    )


def test_ac2_rule_only_an_exhausted_failed_ladder_is_a_hand_back() -> None:
    """The shared rule names a hand-back only when no rung passed and the run failed."""
    assert ladder_is_handed_back([_record(passed=False)], failed=True)
    assert not ladder_is_handed_back(
        [_record(passed=False), _record(passed=True)], failed=True
    )
    assert not ladder_is_handed_back([], failed=True)
    assert not ladder_is_handed_back([_record(passed=False)], failed=False)
