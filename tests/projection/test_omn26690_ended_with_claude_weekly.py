# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The weekly "ended with Claude" figure counts returned_to_caller rows (OMN-26690 AC3).

The OMN-26623 weekly exposure served two figures. The third, the runs a ladder
handed back to Claude, was not served because no run was stored
``returned_to_caller`` (fixed by omnimarket#7753). The rows below are written by
the real local port and read back through the real projection read handler.

H1 a hand-back row is counted in its week, task type and first-rung model, and a
   gate refusal and a success beside it are not;
H2 a week of only gate refusals serves a count of 0 over real runs, and a week
   with no runs serves no rate, never 0%;
H3 the served count equals an independent count of the recorded rows, and the
   first two figures stay served.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)
from omnimarket.models.model_projection_read import ModelProjectionReadRequest
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_projection_read_effect.handlers.handler_projection_read import (
    HandlerProjectionRead,
)
from omnimarket.nodes.node_projection_read_effect.ports.sqlite_row_source import (
    SqliteTableRowSource,
)
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.sqlite_database import (
    SqliteDatabaseAdapter,
    reconcile_existing_store,
)

pytestmark = pytest.mark.unit

_WEEKLY = "onex.snapshot.projection.delegation.quality-weekly.v1"
_TENANT = "omninode"
_RECORDED_TENANT = "0af28cd0-0654-42e0-a050-358ee8240940"
_ROOT = Path(__file__).resolve().parents[2]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_projection_delegation/contract.yaml"
_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "omn26623_recorded_delegation_rows.json"
)

_Run = tuple[bool, list[dict[str, object]]]


def _topics() -> dict[str, Any]:
    return {
        cfg.topic: cfg
        for cfg in load_projection_exposures_from_contract(
            yaml.safe_load(_CONTRACT.read_text(encoding="utf-8")),
            "node_projection_delegation",
            _CONTRACT,
        )
    }


def _served(path: Path, tenant: str = _TENANT) -> list[dict[str, Any]]:
    reconcile_existing_store(
        path
    )  # the dashboard reconciles the store before it serves it
    handler = HandlerProjectionRead(
        topic_map=_topics(), row_source=SqliteTableRowSource(path)
    )
    result = asyncio.run(
        handler.handle(
            ModelProjectionReadRequest(topic=_WEEKLY, tenant_id=tenant, limit=500)
        )
    )
    assert result.http_status == 200, result.response
    rows = (result.response or {})["rows"]
    if not rows:
        return []
    assert len(rows) == 1
    cells: Any = rows[0]["cells"]
    if isinstance(cells, str):
        cells = json.loads(cells)
    return list(cells)


def _attempt(*, tier: str, passed: bool) -> dict[str, object]:
    """One ladder rung, built by the producer's own attempt model."""
    return ModelDelegateSkillAttemptRecord(
        tier=tier,
        backend_id=f"backend-{tier}",
        model_id=f"model-{tier}",
        quality_gate_passed=passed,
        quality_score=1.0 if passed else 0.43,
        acceptance_decision="accept" if passed else "climb",
        acceptance_reason="quality_bar_met" if passed else "deterministic_floor_failed",
        acceptance_detail="actual_score=0.430 required_bar=0.800",
    ).model_dump(mode="json")


def _hand_back() -> _Run:
    """No rung passed: the AC1 path of omnimarket#7753 stores returned_to_caller."""
    return False, [
        _attempt(tier="local", passed=False),
        _attempt(tier="cheap", passed=False),
    ]


def _gate_refusal() -> _Run:
    """A rung passed its gate and the run still failed: not a hand-back (AC2 control)."""
    return False, [
        _attempt(tier="local", passed=False),
        _attempt(tier="cheap", passed=True),
    ]


def _success() -> _Run:
    return True, [_attempt(tier="local", passed=True)]


def _write_run(path: Path, run: _Run, created_at: str) -> None:
    """Write one run through the real local port, then stamp its week."""
    passed, attempts = run
    correlation_id = uuid4()
    LocalDelegationDispatchPort(evidence_db_path=path)._project_evidence(
        correlation_id=correlation_id,
        task_type="document",
        endpoint_ref="local",
        model_id="model-local",
        result=ModelLlmDelegationCallResult(
            request_id=f"req-{correlation_id}",
            success=passed,
            content="ok" if passed else None,
            tokens_in=11,
            tokens_out=22,
            latency_ms=33,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        ),
        prompt="the prompt",
        source_session_id=None,
        tenant_id=_TENANT,
        quality_passed=passed,
        failure_message="" if passed else "WEAK_OUTPUT: below the bar",
        cost_usd=Decimal("0"),
        baseline_savings=None,
        escalation_count=max(len(attempts) - 1, 0),
        attempts=attempts,
        actual_score=1.0 if passed else 0.43,
        required_bar=0.8,
    )
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "UPDATE delegation_events SET created_at = ? WHERE correlation_id = ?",
            (created_at, str(correlation_id)),
        )
        connection.commit()
    finally:
        connection.close()


def _stored_causes(path: Path) -> set[str | None]:
    connection = sqlite3.connect(path)
    try:
        return {
            row[0]
            for row in connection.execute(
                "SELECT terminal_failure_cause FROM delegation_events"
            )
        }
    finally:
        connection.close()


def test_h1_a_hand_back_is_counted_and_a_gate_refusal_and_a_success_are_not(
    tmp_path: Path,
) -> None:
    """AC3: one hand-back, one gate refusal and one success in one week serve 1."""
    path = tmp_path / "delegation.sqlite"
    for run in (_hand_back(), _gate_refusal(), _success()):
        _write_run(path, run, "2026-12-09T10:00:00+00:00")
    stored = _stored_causes(path)
    assert "returned_to_caller" in stored, "the port did not store the hand-back"
    assert "quality_gate_refused" in stored, "the port did not store the refusal"

    cells = [c for c in _served(path) if c["model_id"] == "model-local" and c["runs"]]

    assert len(cells) == 1
    assert cells[0]["runs"] == 3
    assert cells[0]["ended_with_claude"] == 1


def test_h2_a_week_of_gate_refusals_serves_zero_and_an_empty_week_serves_no_rate(
    tmp_path: Path,
) -> None:
    """AC3 control: refusals count 0 of real runs; a week with no runs serves no rate."""
    path = tmp_path / "delegation.sqlite"
    _write_run(path, _gate_refusal(), "2026-12-02T10:00:00+00:00")
    _write_run(path, _gate_refusal(), "2026-12-16T10:00:00+00:00")

    by_week = {
        c["week_start"]: c for c in _served(path) if c["model_id"] == "model-local"
    }
    weeks = sorted(by_week)

    assert len(weeks) == 3
    for week in (weeks[0], weeks[2]):
        assert by_week[week]["runs"] == 1
        assert by_week[week]["ended_with_claude"] == 0
        assert by_week[week]["ended_with_claude_rate"] == 0.0
    middle = by_week[weeks[1]]
    assert middle["runs"] == 0
    assert middle["ended_with_claude"] == 0
    assert middle["ended_with_claude_rate"] is None


def _direct_ended_count(rows: list[dict[str, Any]]) -> dict[tuple[str, str, str], int]:
    """Independent count: eligible rows whose stored cause is returned_to_caller."""
    counts: dict[tuple[str, str, str], int] = {}
    for row in rows:
        if row["data_source"] == "experiment" or not row["attempt_history"]:
            continue
        year, week, _ = datetime.fromisoformat(str(row["created_at"])).isocalendar()
        key = (
            f"{year}-W{week:02d}",
            str(row["task_type"]),
            str(row["attempt_history"][0]["model_id"]),
        )
        counts[key] = counts.get(key, 0) + int(
            row["terminal_failure_cause"] == "returned_to_caller"
        )
    return counts


def test_h3_the_served_count_equals_a_direct_count_and_the_first_two_figures_hold(
    tmp_path: Path,
) -> None:
    """AC3 direct count over the recorded rows, with some failed runs recorded handed back."""
    rows = json.loads(_FIXTURE.read_text(encoding="utf-8"))["rows"]
    refused = [
        r
        for r in rows
        if r["terminal_failure_cause"] == "quality_gate_refused"
        and r["data_source"] != "experiment"
        and r["attempt_history"]
    ]
    assert len(refused) >= 3
    for row in refused[:2]:
        row["terminal_failure_cause"] = "returned_to_caller"
    path = tmp_path / "delegation.sqlite"
    adapter = SqliteDatabaseAdapter(path)
    for row in rows:
        adapter.upsert(
            "delegation_events",
            "correlation_id",
            {
                **row,
                "tenant_id": _RECORDED_TENANT,
                "attempt_history": json.dumps(row["attempt_history"]),
            },
        )

    served = _served(path, _RECORDED_TENANT)
    expected = _direct_ended_count(rows)

    assert sum(expected.values()) >= 1, "the fixture must hold a hand-back eligible row"
    assert served
    for cell in served:
        key = (str(cell["iso_week"]), str(cell["task_type"]), str(cell["model_id"]))
        assert cell["ended_with_claude"] == expected.get(key, 0), key
        assert "first_try_passes" in cell
        assert "moved_down_chain" in cell
