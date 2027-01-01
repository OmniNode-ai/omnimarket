# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Traced code job events name every attempt and check."""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    DelegatePinViolationError,
    ModelDelegatePin,
    ModelTurnReply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers import (
    code_job_events,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_delegate_answer import (
    left_the_pin,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.pin_receipt import (
    DelegateRun,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_job_events import (
    TRACED,
    Ports,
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


def _earlier(run_id: str, *, cut_off: bool = True) -> ModelTurnReply:
    return ModelTurnReply(
        run_id=run_id,
        ok=False,
        model="lane-model",
        tokens_in=11,
        tokens_out=7,
        cut_off=cut_off,
    )


def _attempts(publisher: Publisher) -> list[dict[str, object]]:
    attempts = _traced(publisher)["attempts"]
    assert isinstance(attempts, list)
    return attempts


def test_code_job_trace_a_repeated_call_is_listed_before_its_answer() -> None:
    last = answer(1)
    _, _, publisher, _ = drive([last.after(_earlier("run-cut"))], check_passes=(True,))
    first, second = _attempts(publisher)
    assert first == {
        "attempt": 1,
        "turn": 1,
        "run_id": "run-cut",
        "model": "lane-model",
        "tokens_in": 11,
        "tokens_out": 7,
        "outcome": "cut_off",
    }
    assert (second["attempt"], second["turn"]) == (2, 1)
    assert second["run_id"] == last.run_id
    assert second["outcome"] == "answered"
    assert _traced(publisher)["cut_off_calls"] == 1


def test_code_job_trace_a_repeated_call_that_was_not_cut_off_is_invalid() -> None:
    reply = answer(1).after(_earlier("run-bad", cut_off=False))
    _, _, publisher, _ = drive([reply], check_passes=(True,))
    assert [a["outcome"] for a in _attempts(publisher)] == ["invalid", "answered"]
    assert _traced(publisher)["cut_off_calls"] == 0


def test_code_job_trace_turns_count_questions() -> None:
    invalid = ModelTurnReply(run_id="run-1", ok=False, invalid_reason="boom")
    _, _, publisher, _ = drive(
        [invalid.after(_earlier("run-cut")), answer(2)], check_passes=(True,)
    )
    attempts = _attempts(publisher)
    assert [a["attempt"] for a in attempts] == [1, 2, 3]
    assert [a["turn"] for a in attempts] == [1, 1, 2]


def test_code_job_trace_a_chain_of_repeats_keeps_every_call() -> None:
    third = answer(1)
    reply = third.after(_earlier("run-b").after(_earlier("run-a")))
    _, _, publisher, _ = drive([reply], check_passes=(True,))
    assert [a["run_id"] for a in _attempts(publisher)] == [
        "run-a",
        "run-b",
        third.run_id,
    ]
    assert _traced(publisher)["cut_off_calls"] == 2


def test_code_job_trace_an_answer_without_a_run_id_keeps_its_earlier_call() -> None:
    nameless = answer(1).model_copy(update={"run_id": ""})
    _, _, publisher, _ = drive([nameless.after(_earlier("run-cut"))])
    attempts = _attempts(publisher)
    assert [a["run_id"] for a in attempts][:2] == ["run-cut", ""]
    assert [a["outcome"] for a in attempts][:2] == ["cut_off", "invalid"]


def _leave_the_pin(
    monkeypatch: pytest.MonkeyPatch, reply: ModelTurnReply | None
) -> tuple[object, Publisher]:
    error = DelegatePinViolationError("turn pinned to backend 'a' was not served there")
    error.reply = reply

    def delegate(*_args: object, **_kwargs: object) -> ModelTurnReply:
        raise error

    monkeypatch.setattr(Ports, "delegate", delegate)
    result, _, publisher, _ = drive([])
    return result.status, publisher


def test_code_job_trace_a_run_that_left_its_pin_keeps_both_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    left = _earlier("run-wrong", cut_off=False).after(_earlier("run-cut"))
    status, publisher = _leave_the_pin(monkeypatch, left)
    assert status == "delegate_failed"
    attempts = _attempts(publisher)
    assert [a["run_id"] for a in attempts] == ["run-cut", "run-wrong"]
    assert [a["outcome"] for a in attempts] == ["cut_off", "invalid"]
    assert [a["turn"] for a in attempts] == [1, 1]
    assert _traced(publisher)["cut_off_calls"] == 1


def test_code_job_trace_a_cut_off_run_outside_its_pin_stays_a_failed_delegate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, publisher = _leave_the_pin(monkeypatch, _earlier("run-cut"))
    assert status == "delegate_failed"
    assert [a["outcome"] for a in _attempts(publisher)] == ["cut_off"]


def test_code_job_trace_a_left_pin_without_a_reply_is_one_invalid_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, publisher = _leave_the_pin(monkeypatch, None)
    assert status == "delegate_failed"
    (only,) = _attempts(publisher)
    assert (only["run_id"], only["outcome"]) == ("", "invalid")


def _lost_call(run: DelegateRun) -> ModelTurnReply:
    pin = ModelDelegatePin(
        backend_id="a", host="model.example", endpoint_url="https://model.example"
    )
    reply = left_the_pin(pin, "violation text", run, None).reply
    assert reply is not None
    return reply


def test_code_job_trace_an_unverified_run_that_left_its_pin_gives_no_run_id() -> None:
    run = DelegateRun(run_id="run-1", problem="unverified", receipt_text="")
    assert _lost_call(run).run_id == ""


def test_code_job_trace_a_cut_off_run_that_left_its_pin_is_marked_cut_off() -> None:
    run = DelegateRun(run_id="run-1", receipt_text=json.dumps({"status": "timeout"}))
    assert _lost_call(run).cut_off
