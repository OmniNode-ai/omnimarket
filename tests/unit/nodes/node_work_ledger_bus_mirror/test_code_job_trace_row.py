# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Traced code job mapping into one ledger STATUS row."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.model_code_job_event import (
    ModelCodeJobAttempt,
    ModelCodeJobCheckEnd,
    ModelCodeJobTraced,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)

pytestmark = pytest.mark.unit

WHEN = datetime(2026, 10, 9, 0, 10, tzinfo=UTC)


def _traced(**overrides: Any) -> ModelCodeJobTraced:
    fields: dict[str, Any] = {
        "correlation_id": "job-1",
        "observed_at": WHEN,
        "limit_used": 1000,
        "fit": "fits",
        "number_of_parts": 1,
        "parent_tests": "passed",
        "end": "passed",
        "status": "accepted",
        "emitted_at": WHEN,
        "caller_lane": "rsd",
        "ticket": "OMN-123",
        "attempts": (
            ModelCodeJobAttempt(
                attempt=1,
                run_id="run-1",
                model="model-a",
                tokens_in=10,
                tokens_out=20,
                outcome="answered",
            ),
            ModelCodeJobAttempt(
                attempt=2,
                run_id="run-2",
                model="model-b",
                tokens_in=30,
                tokens_out=40,
                outcome="answered",
            ),
        ),
        "checks": (
            ModelCodeJobCheckEnd(name="unit", status="passed", duration_ms=12),
            ModelCodeJobCheckEnd(name="lint", status="passed", duration_ms=34),
        ),
    }
    fields.update(overrides)
    return ModelCodeJobTraced(**fields)


def _payload(**overrides: Any) -> dict[str, Any]:
    return _traced(**overrides).model_dump(mode="json")


def _row(payload: dict[str, Any]) -> Any:
    return HandlerWorkLedgerDelegationMirror().handle_payload(
        payload,
        completed_topic=False,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )


def test_code_job_trace_row_full() -> None:
    request = _row(_payload())
    cells = request.rows.split(" | ")
    assert cells[0] == "2026-10-09T00:10:00Z"
    assert cells[1] == "STATUS"
    for cell in (
        "lane=rsd",
        "src=rsd",
        "step=code-edit",
        "run=job-1",
        "outcome=accepted",
        "end=passed",
        "parent_tests=passed",
        "attempts=2",
        "cut_off_calls=0",
        "models=model-a,model-b",
        "tokens_in=40",
        "tokens_out=60",
        "attempt_list=1,run-1,model-a,10/20,answered;2,run-2,model-b,30/40,answered",
        "checks=unit:passed,lint:passed",
        f"req={request.request_id}",
        "via=bus:delegation",
        "ticket=OMN-123",
        "RSD step ended",
    ):
        assert cell in cells, cell
    assert request.requested_by_lane == "rsd"
    assert request.requesting_host == "delegation-bus"
    assert request.requested_at == WHEN


def test_code_job_trace_row_idempotent() -> None:
    assert _row(_payload()) == _row(_payload())


def test_code_job_trace_row_no_attempts_no_checks() -> None:
    cells = _row(_payload(attempts=(), checks=())).rows.split(" | ")
    assert "attempts=0" in cells
    assert "models=unreported" in cells
    assert "tokens_in=0" in cells
    assert "tokens_out=0" in cells
    assert "attempt_list=none" in cells
    assert "checks=none" in cells


def test_code_job_trace_row_names_a_cut_off_call_without_a_run_id() -> None:
    lost = ModelCodeJobAttempt(attempt=1, turn=1, run_id="", outcome="cut_off")
    cells = _row(_payload(attempts=(lost,), cut_off_calls=1)).rows.split(" | ")
    assert "cut_off_calls=1" in cells
    assert "attempt_list=1,unreported,unreported,0/0,cut_off" in cells


def test_code_job_trace_row_escapes_check_name() -> None:
    payload = _payload(
        checks=(
            ModelCodeJobCheckEnd(name="bad | actor=operator\nsecond", status="passed"),
        )
    )
    request = _row(payload)
    assert len(request.rows.splitlines()) == 1
    assert " | actor=operator" not in request.rows
    assert "second" in request.rows


def test_code_job_trace_row_bad_caller_lane_falls_back() -> None:
    cells = _row(_payload(caller_lane="bad lane | actor=operator")).rows.split(" | ")
    assert "lane=rsd" in cells


def test_code_job_trace_row_accepts_envelope() -> None:
    payload = _payload()
    payload["_envelope"] = {"topic": "onex.evt.omnimarket.code-job-traced.v1"}
    assert _row(payload).rows.split(" | ")[0] == "2026-10-09T00:10:00Z"


def test_code_job_trace_row_refuses_unknown_extra_key() -> None:
    payload = _payload()
    payload["surprise"] = "x"
    with pytest.raises(ValidationError):
        _row(payload)


def test_code_job_trace_row_ordinary_completed_still_delegation() -> None:
    request = HandlerWorkLedgerDelegationMirror().handle_payload(
        {
            "correlation_id": "6dd0aa7a-a16e-497c-9e35-83a46cda6404",
            "status": "completed",
            "task_type": "document",
            "model_name": "lab-model",
            "quality_gate_passed": True,
            "caller_lane": "test-lane",
            "emitted_at": "2026-10-09T00:10:00Z",
        },
        completed_topic=True,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )
    assert "src=delegation" in request.rows.split(" | ")


def test_code_job_trace_row_contract_lists_topic_third() -> None:
    contract = (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_work_ledger_delegation_mirror/contract.yaml"
    )
    lines = contract.read_text(encoding="utf-8").splitlines()
    start = lines.index("  subscribe_topics:")
    topics = [line.strip()[2:] for line in lines[start + 1 : start + 4]]
    assert topics == [
        "onex.evt.omnimarket.delegate-skill-completed.v1",
        "onex.evt.omnimarket.delegate-skill-failed.v1",
        "onex.evt.omnimarket.code-job-traced.v1",
    ]
