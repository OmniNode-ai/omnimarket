# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Traced code job events name every attempt and check."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.delegated_code_edit.loop_ports import DelegatedCodeEditPorts
from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    DelegateCallLostError,
    DelegatePinViolationError,
    HandlerDelegatedCodeEditOrchestrator,
    ModelDeclaredCheck,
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
    ENDED,
    PLANNED,
    TRACED,
    Ports,
    Publisher,
    answer,
    cut,
    drive,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_handler_delegated_code_edit_orchestrator import (
    _a,
    _reply,
    _request,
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
        "correlation_id": "",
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


def _port_error_on_turn_2(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> tuple[Any, list[dict[str, object]], Any]:
    served = [answer(1).model_copy(update={"actions": ()})]

    def delegate(*_args: object, **_kwargs: object) -> ModelTurnReply:
        if served:
            return served.pop()
        raise error

    monkeypatch.setattr(Ports, "delegate", delegate)
    result, ports, publisher, request = drive([])
    receipt: Any = ports.receipts[request.correlation_id]
    return result, _attempts(publisher), receipt["turns"]


def test_code_job_trace_a_call_the_port_lost_is_one_invalid_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lost = DelegateCallLostError("no such program")
    lost.reply = ModelTurnReply(
        run_id="", ok=False, invalid_reason="OSError: no such program"
    ).after(_earlier("run-cut"))
    lost.__cause__ = OSError("no such program")
    result, attempts, turns = _port_error_on_turn_2(monkeypatch, lost)
    assert result.status == "infra_error"
    assert result.detail == "unexpected OSError: no such program"
    assert [(a["turn"], a["run_id"], a["outcome"]) for a in attempts[1:]] == [
        (2, "run-cut", "cut_off"),
        (2, "", "invalid"),
    ]
    assert attempts[0]["outcome"] == "answered"
    assert result.turns == 2
    assert [turn["turn"] for turn in turns] == [1, 2]
    assert "no such program" in turns[1]["invalid_reason"]


def test_code_job_trace_an_error_before_any_call_is_no_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, attempts, turns = _port_error_on_turn_2(
        monkeypatch, PermissionError("the prompt file cannot be written")
    )
    assert result.status == "infra_error"
    assert "PermissionError" in result.detail
    assert [a["turn"] for a in attempts] == [1]
    assert [turn["turn"] for turn in turns] == [1]


def _resumed(
    *segments: list[ModelTurnReply],
) -> tuple[list[dict[str, Any]], Publisher, dict[str, Any]]:
    """Run one job, resume it once per further segment, and give the traces in order."""
    _, ports, publisher, request = drive(segments[0])
    for turns in segments[1:]:
        ports.turns = turns
        ports.check_passes = [True]
        handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
        handler.run(request, resume=True)
    traces = [body for topic, body in publisher.sent if topic == TRACED]
    return traces, publisher, ports.receipts[request.correlation_id]


def _looked(n: int) -> ModelTurnReply:
    return answer(n).model_copy(update={"actions": answer(n).actions[:1]})


def _dead(run_id: str) -> ModelTurnReply:
    return ModelTurnReply(run_id=run_id, ok=False, invalid_reason="gone")


def test_code_job_trace_a_resumed_job_sends_its_own_calls_once() -> None:
    first = [_looked(1), _dead("dead-1"), _dead("dead-2")]
    traces, publisher, receipt = _resumed(first, [answer(2)])
    assert [trace["segment"] for trace in traces] == [1, 2]
    assert [[a["turn"] for a in trace["attempts"]] for trace in traces] == [
        [1, 2, 3],
        [2],
    ]
    assert [a["attempt"] for a in traces[1]["attempts"]] == [1]
    assert traces[1]["attempts"][0]["run_id"] == answer(2).run_id
    assert traces[1]["end"] == "passed"
    assert traces[1]["correlation_id"] == traces[0]["correlation_id"]
    for name in ("size_of_work", "limit_used", "fit", "number_of_parts"):
        assert traces[1][name] == traces[0][name]
    topics = [topic for topic, _ in publisher.sent]
    assert (topics.count(PLANNED), topics.count(ENDED)) == (1, 1)
    assert receipt["code_job_events"] == {
        "planned": "published",
        "ended": "published",
        "traced": "published",
        "traced-2": "published",
    }


def test_code_job_trace_every_resume_has_its_own_number() -> None:
    first = [_looked(1), _dead("dead-1"), _dead("dead-2")]
    second = [_dead("dead-3"), _dead("dead-4")]
    traces, _, receipt = _resumed(first, second, [answer(2)])
    assert [trace["segment"] for trace in traces] == [1, 2, 3]
    runs = [a["run_id"] for trace in traces for a in trace["attempts"]]
    assert len(runs) == len(set(runs)) == 6
    assert set(receipt["code_job_events"]) == {
        "planned",
        "ended",
        "traced",
        "traced-2",
        "traced-3",
    }


def test_code_job_trace_a_job_resumed_without_its_job_record_sends_none() -> None:
    _, ports, publisher, request = drive([_looked(1), _dead("a"), _dead("b")])
    ports.receipts[request.correlation_id]["code_job"] = None
    sent = len(publisher.sent)
    ports.turns = [answer(2)]
    ports.check_passes = [True]
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    assert handler.run(request, resume=True).status == "accepted"
    assert len(publisher.sent) == sent


def test_code_job_trace_an_unread_job_record_never_costs_the_job() -> None:
    _, ports, publisher, request = drive([_looked(1), _dead("a"), _dead("b")])
    ports.receipts[request.correlation_id]["code_job"] = {"of": "an older form"}
    sent = len(publisher.sent)
    ports.turns = [answer(2)]
    ports.check_passes = [True]
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    assert handler.run(request, resume=True).status == "accepted"
    assert len(publisher.sent) == sent
    receipt: Any = ports.receipts[request.correlation_id]
    assert receipt["code_job_events"]["traced"] == "published"
    assert receipt["code_job_events"]["traced-2"] == "failed: unread record"


@pytest.mark.parametrize(
    "sent", [["published"], "published", 7, [], "", 0, False, {"ended": {"a": 1}}]
)
def test_code_job_trace_an_unread_publish_record_never_costs_the_job(
    sent: object,
) -> None:
    _, ports, publisher, request = drive([_looked(1), _dead("a"), _dead("b")])
    prior: Any = ports.receipts[request.correlation_id]
    prior["code_job_events"] = sent
    ports.turns = [answer(2)]
    ports.check_passes = [True]
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    assert handler.run(request, resume=True).status == "accepted"
    receipt: Any = ports.receipts[request.correlation_id]
    assert receipt["code_job_events"] == {
        "earlier": "failed: unread record",
        "traced-2": "published",
    }
    assert request.correlation_id not in ports.claimed


def test_code_job_trace_a_resume_without_a_check_names_no_earlier_check() -> None:
    changed = _looked(1)
    finish = answer(2).model_copy(update={"actions": answer(2).actions[1:]})
    _, ports, publisher, request = drive(
        [changed, finish, _dead("dead-1"), _dead("dead-2")], check_passes=(False,)
    )
    first = [body for topic, body in publisher.sent if topic == TRACED]
    assert [check["status"] for check in first[0]["checks"]] == ["failed"]
    ports.turns = [_dead("dead-3"), _dead("dead-4")]
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    handler.run(request, resume=True)
    second = [body for topic, body in publisher.sent if topic == TRACED][1]
    assert second["checks"] == []
    assert second["parent_tests"] != "passed"
    receipt: Any = ports.receipts[request.correlation_id]
    assert [check["status"] for check in receipt["checks"]] == ["failed"]


def _listed(trace: dict[str, Any], key: str) -> list[tuple[int | None, str, str]]:
    return [(c["turn"], c["name"], c["status"]) for c in trace[key]]


def _single(n: int) -> ModelTurnReply:
    return _reply(n, _a("run_check", name="tests"))


def _finish(n: int) -> ModelTurnReply:
    return _reply(n, _a("finish", summary="done"))


def test_code_job_trace_names_every_check_that_ran() -> None:
    """Single checks before, between and the suites that failed first all stand in the trace."""
    _, ports, publisher, _ = drive(
        [_looked(1), _single(2), _finish(3), _single(4), _finish(5)],
        check_passes=(False, False, True, True),
    )
    traced: Any = _traced(publisher)
    assert ports.checks_run == ["tests"] * 4
    assert _listed(traced, "checks") == [(None, "tests", "passed")]
    assert _listed(traced, "other_checks") == [
        (2, "tests", "failed"),
        (3, "tests", "failed"),
        (4, "tests", "passed"),
    ]
    assert traced["parent_tests"] == "passed"


def test_code_job_trace_a_check_after_the_last_suite_is_no_suite() -> None:
    _, _, publisher, _ = drive(
        [_looked(1), _finish(2), _single(3), _dead("dead-1"), _dead("dead-2")],
        check_passes=(False, False),
    )
    traced: Any = _traced(publisher)
    assert _listed(traced, "checks") == [(None, "tests", "failed")]
    assert _listed(traced, "other_checks") == [(3, "tests", "failed")]


def test_code_job_trace_a_suite_that_broke_off_is_still_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second check of the suite cannot be started at all; the first one ran."""
    checks = (
        ModelDeclaredCheck(name="tests", argv=("t",)),
        ModelDeclaredCheck(name="types", argv=("m",)),
    )
    ports = Ports([answer(1)], check_passes=(True,), log=[])
    real = ports.run_check

    def second_breaks(request: Any, check: ModelDeclaredCheck) -> Any:
        if check.name == "types":
            raise OSError("no such program")
        return real(request, check)

    monkeypatch.setattr(ports, "run_check", second_breaks)
    publisher = Publisher([], ())
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    handler.run(_request(checks=checks))
    traced: Any = _traced(publisher)
    assert traced["checks"] == []
    assert _listed(traced, "other_checks") == [(1, "tests", "passed")]


def test_code_job_trace_a_real_check_that_prints_no_text_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real port, a byte that is no text: the finished check stands in the trace once."""
    program = "import os; os.write(1, bytes([255]))"
    check = ModelDeclaredCheck(name="bytes", argv=(sys.executable, "-c", program))
    ports = Ports([answer(1)], check_passes=(), log=[])
    real = DelegatedCodeEditPorts(onex=tmp_path / "onex", state_root=tmp_path)

    def run_check(request: Any, asked: ModelDeclaredCheck) -> Any:
        here = request.model_copy(update={"workspace_root": str(tmp_path)})
        return real.run_check(here, asked)

    monkeypatch.setattr(ports, "run_check", run_check)
    publisher = Publisher([], ())
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    assert handler.run(_request(checks=(check,))).status == "accepted"
    traced: Any = _traced(publisher)
    assert _listed(traced, "checks") == [(None, "bytes", "passed")]
    assert traced["other_checks"] == []


def test_code_job_trace_a_later_suite_that_broke_off_leaves_the_whole_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first suite stays the last whole one; what the broken one ran stands apart."""
    checks = (
        ModelDeclaredCheck(name="tests", argv=("t",)),
        ModelDeclaredCheck(name="types", argv=("m",)),
    )
    ports = Ports(
        [_looked(1), _finish(2), _finish(3)], check_passes=(True, False, True), log=[]
    )
    real = ports.run_check

    def fourth_breaks(request: Any, check: ModelDeclaredCheck) -> Any:
        if len(ports.checks_run) == 3:
            raise OSError("no such program")
        return real(request, check)

    monkeypatch.setattr(ports, "run_check", fourth_breaks)
    publisher = Publisher([], ())
    handler = HandlerDelegatedCodeEditOrchestrator(ports, events=publisher)
    handler.run(_request(checks=checks))
    traced: Any = _traced(publisher)
    assert _listed(traced, "checks") == [
        (None, "tests", "passed"),
        (None, "types", "failed"),
    ]
    assert _listed(traced, "other_checks") == [(3, "tests", "passed")]


def test_code_job_trace_a_resumed_job_names_only_its_own_single_checks() -> None:
    traces, _, _ = _resumed(
        [_looked(1), _single(2), _dead("dead-1"), _dead("dead-2")],
        [_single(3), _dead("dead-3"), _dead("dead-4")],
    )
    assert [name for _, name, _ in _listed(traces[0], "other_checks")] == ["tests"]
    assert len(traces[1]["other_checks"]) == 1
    assert traces[1]["checks"] == []


def test_code_job_trace_the_ended_event_knows_nothing_of_other_checks() -> None:
    _, _, publisher, _ = drive(
        [_looked(1), _single(2), _finish(3)], check_passes=(True, True)
    )
    ended = [body for topic, body in publisher.sent if topic == ENDED]
    assert "other_checks" not in ended[0]
