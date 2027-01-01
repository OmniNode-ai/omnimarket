# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Traced code job mapping into one ledger STATUS row."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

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


def test_code_job_trace_row_of_a_resumed_job_is_a_row_of_its_own() -> None:
    first, second, third = (_row(_payload(segment=n)) for n in (1, 2, 3))
    assert first == _row(_payload())
    assert len({r.request_id for r in (first, second, third)}) == 3
    assert "segment=2" in second.rows.split(" | ")
    assert "segment=" not in first.rows
    assert second == _row(_payload(segment=2))


def test_code_job_trace_row_of_an_event_without_a_segment_is_the_first() -> None:
    payload = _payload()
    del payload["segment"]
    assert _row(payload) == _row(_payload())


def test_code_job_trace_row_two_resumes_of_one_receipt_are_two_rows() -> None:
    """Two resumes that started from one receipt carry one segment number and other calls."""
    attempts = _traced().attempts
    first = _row(_payload(segment=2, attempts=attempts[:1]))
    second = _row(_payload(segment=2, attempts=attempts[1:]))
    assert first.request_id != second.request_id
    assert first == _row(_payload(segment=2, attempts=attempts[:1]))


def test_code_job_trace_row_two_resumes_of_one_moment_are_two_rows() -> None:
    """Same number, same time and no call at all: another result of a check is another run."""
    checks = [{"name": "unit", "status": "failed", "duration_ms": 1}]
    first = _row(_payload(segment=2, attempts=(), checks=checks))
    checks = [{**checks[0], "status": "passed"}]
    second = _row(_payload(segment=2, attempts=(), checks=checks))
    assert first.request_id != second.request_id


def test_code_job_trace_row_two_resumes_with_equal_calls_are_two_rows() -> None:
    """A timed-out call has no run id and no tokens; the time of the event tells two apart."""
    event = _payload(segment=2, attempts=())
    later = {**event, "emitted_at": "2026-12-31T23:59:59.250000Z"}
    later_still = {**event, "emitted_at": "2026-12-31T23:59:59.750000Z"}
    assert _row(later).request_id != _row(later_still).request_id
    assert _row(later) == _row(dict(later))


def test_code_job_trace_row_number_of_a_resumed_part_is_pinned() -> None:
    """A redelivery after an update of this code must give the number the row already has."""
    payload = _payload(segment=2)
    pinned = "b156c649-0ef9-5693-9463-7c75b558c659"
    assert str(_row(payload).request_id) == pinned
    other_zone = {"emitted_at": "2026-10-09T02:10:00+02:00"}
    assert str(_row({**payload, **other_zone}).request_id) == pinned
    unset = {key: said for key, said in payload.items() if said is not None}
    assert str(_row(unset).request_id) == pinned


def test_code_job_trace_row_names_the_other_checks_with_their_turn() -> None:
    other = [
        {"name": "unit", "status": "failed", "turn": 2},
        {"name": "li nt", "status": "passed", "turn": 4},
    ]
    cells = _row(_payload(other_checks=other)).rows.split(" | ")
    assert "other_checks=2:unit:failed,4:li%20nt:passed" in cells
    assert "checks=unit:passed,lint:passed" in cells


def test_code_job_trace_row_without_other_checks_reads_as_before() -> None:
    row = _row(_payload())
    assert "other_checks" not in row.rows
    assert row.request_id == _row(_payload(other_checks=[])).request_id


def test_code_job_trace_row_of_a_first_run_keeps_its_old_number() -> None:
    """The number of a first run hangs on the run alone, as before resumes had rows."""
    later = WHEN + timedelta(hours=1)
    for payload in (_payload(), _payload(emitted_at=later, observed_at=later)):
        assert _row(payload).request_id == uuid5(
            NAMESPACE_URL, "onex:work-ledger:code-job:job-1"
        )
