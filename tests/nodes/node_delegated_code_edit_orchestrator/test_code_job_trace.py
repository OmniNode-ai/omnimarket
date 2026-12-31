# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Traced code job events name every attempt and check."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_delegated_code_edit_orchestrator import ModelTurnReply
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers import (
    code_job_events,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_job_events import (
    TRACED,
    Publisher,
    answer,
    cut,
    drive,
)

pytestmark = pytest.mark.unit


def _traced(publisher: Publisher) -> dict[str, object]:
    for topic, body in publisher.sent:
        if topic == TRACED:
            return body
    raise AssertionError(f"no traced event in {[t for t, _ in publisher.sent]}")


def test_code_job_trace_one_answered_attempt() -> None:
    result, _, publisher, _ = drive(
        [answer(1)], check_passes=(True,), caller_lane="dev", ticket="OMN-1"
    )
    assert result.status == "accepted"
    traced = _traced(publisher)
    assert traced["kind"] == "code_job_traced"
    assert traced["emitted_at"] == traced["observed_at"]
    assert traced["ticket"] == "OMN-1"
    assert traced["caller_lane"] == "dev"
    attempts = traced["attempts"]
    assert isinstance(attempts, list)
    assert len(attempts) == 1
    assert attempts[0]["attempt"] == 1
    assert attempts[0]["model"] == "served-model"
    assert attempts[0]["outcome"] == "answered"
    checks = traced["checks"]
    assert isinstance(checks, list)
    assert checks
    assert all("name" in c and "status" in c for c in checks)


def test_code_job_trace_two_cut_off_replies() -> None:
    result, _, publisher, _ = drive([cut(1), cut(2)])
    assert result.status == "cut_off"
    attempts = _traced(publisher)["attempts"]
    assert isinstance(attempts, list)
    assert len(attempts) == 2
    assert [a["attempt"] for a in attempts] == [1, 2]
    assert [a["outcome"] for a in attempts] == ["cut_off", "cut_off"]


def test_code_job_trace_invalid_before_answered() -> None:
    invalid = ModelTurnReply(run_id="run-1", ok=False, invalid_reason="boom")
    _, _, publisher, _ = drive([invalid, answer(2)], check_passes=(True,))
    attempts = _traced(publisher)["attempts"]
    assert isinstance(attempts, list)
    assert [a["outcome"] for a in attempts] == ["invalid", "answered"]


def test_code_job_trace_failed_publish_keeps_result() -> None:
    result, ports, publisher, request = drive(
        [answer(1)], check_passes=(True,), refuse=(TRACED,)
    )
    assert result.status == "accepted"
    topics = [t for t, _ in publisher.sent]
    assert topics.count("onex.evt.omnimarket.code-job-planned.v1") == 1
    assert topics.count("onex.evt.omnimarket.code-job-ended.v1") == 1
    assert TRACED not in topics
    record = ports.receipts[request.correlation_id]["code_job_events"]
    assert str(record["traced"]).startswith("failed: ConnectionError")


def test_code_job_trace_a_fault_in_measuring_keeps_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(_suite: object) -> None:
        raise ValueError("no measure")

    monkeypatch.setattr(code_job_events, "final_tests_of_suite", broken)
    result, ports, _, request = drive([answer(1)], check_passes=(True,))
    assert result.status == "accepted"
    record = ports.receipts[request.correlation_id]["code_job_events"]
    assert str(record["ended"]).startswith("failed: ")
    assert str(record["traced"]).startswith("failed: ")
