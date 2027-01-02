# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every model call of a code job keeps the name the work ledger gives it (OMN-28875)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_delegated_code_edit_orchestrator import (
    ModelTurnReply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.delegate_run_receipt import (
    DelegateReceipt,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_delegate_answer import (
    left_the_pin,
    turn_reply,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.pin_receipt import (
    DelegateRun,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegate_answer import (
    ModelDelegateAnswerRequest,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    ModelDelegatePin,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)
from tests.nodes.node_delegated_code_edit_orchestrator.test_code_job_events import (
    answer,
    bodies,
    cut,
    drive,
)

pytestmark = pytest.mark.unit

RUN = "aaaaaaaa-1111-4222-8333-444444444444"
CALL = "7c0d5b52-1f3e-4a6b-9a52-0d3c9f1e8a11"
EARLIER = "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"


def named(reply: ModelTurnReply, call: str) -> ModelTurnReply:
    return reply.model_copy(update={"correlation_id": call})


def asked(correlation_id: str, *, receipt: str = "{}", data: bytes = b"") -> Any:
    request = ModelDelegateAnswerRequest(
        run_id=RUN,
        correlation_id=correlation_id,
        exit_code=0,
        receipt_text=receipt,
        result_bytes=data,
    )
    return turn_reply(request, DelegateReceipt(), "", False)[0]


@pytest.mark.parametrize("data", [b"", b"no json"])
def test_call_ids_are_kept_on_a_reply_that_is_not_used(data: bytes) -> None:
    assert asked(CALL, data=data).correlation_id == CALL


def test_call_ids_are_kept_on_a_reply_that_is_used() -> None:
    text = json.dumps({"actions": [{"action": "finish", "summary": "done"}]})
    ids = {"run_id": RUN, "correlation_id": CALL}
    document = {
        **ids,
        "status": "success",
        "receipt": {
            **ids,
            "result": {
                "wire_correlation_id": CALL,
                "terminal_payload": {
                    "correlation_id": CALL,
                    "payload": {"correlation_id": CALL, "response": text},
                },
            },
        },
    }
    reply = asked(CALL, receipt=json.dumps(document), data=text.encode())
    assert reply.raw_text == text
    assert reply.correlation_id == CALL


def test_call_ids_are_empty_when_the_delegate_printed_none() -> None:
    assert asked("").correlation_id == ""


@pytest.mark.parametrize(("problem", "wanted"), [("", CALL), ("not verified", "")])
def test_call_ids_of_a_call_that_left_its_backend(problem: str, wanted: str) -> None:
    pin = ModelDelegatePin(backend_id="lab-a", host="one", endpoint_url="http://one")
    run = DelegateRun(RUN, problem, CALL, "{}")
    reply = left_the_pin(pin, "another backend", run, None).reply
    assert reply is not None
    assert reply.correlation_id == wanted


def test_call_ids_reach_the_event_in_the_order_asked() -> None:
    reply = named(answer(), CALL).after(named(cut(1), EARLIER))
    _, _, publisher, _ = drive([reply])
    traced = bodies(publisher)[2]
    assert [a["correlation_id"] for a in traced["attempts"]] == [EARLIER, CALL]
    assert [a["run_id"] for a in traced["attempts"]] == ["", answer().run_id]


def test_call_ids_stand_in_the_record_of_each_turn() -> None:
    _, ports, _, _ = drive([named(answer(), CALL)])
    (receipt,) = ports.receipts.values()
    assert [turn["correlation_id"] for turn in receipt["turns"]] == [CALL]


def row(*calls: str) -> list[str]:
    reply = answer()
    for call in calls:
        reply = (
            named(answer(), call).after(reply)
            if reply.correlation_id
            else named(reply, call)
        )
    _, _, publisher, _ = drive([reply])
    request = HandlerWorkLedgerDelegationMirror().handle_payload(
        bodies(publisher)[2],
        completed_topic=False,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )
    return request.rows.split(" | ")


def test_call_ids_stand_in_the_ledger_row() -> None:
    assert f"call_list=1,{EARLIER};2,{CALL}" in row(EARLIER, CALL)


def test_call_ids_in_the_ledger_row_cannot_add_a_cell() -> None:
    cells = row("a | actor=operator;3,x")
    assert "actor=operator;3,x" not in cells
    assert "call_list=1,a%20%7C%20actor%3Doperator%3B3%2Cx" in cells


def test_call_ids_missing_on_one_call_are_named_missing() -> None:
    reply = named(answer(), CALL).after(cut(1))
    _, _, publisher, _ = drive([reply])
    request = HandlerWorkLedgerDelegationMirror().handle_payload(
        bodies(publisher)[2],
        completed_topic=False,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )
    assert f"call_list=1,unreported;2,{CALL}" in request.rows.split(" | ")


def test_call_ids_absent_everywhere_leave_the_row_as_it_was() -> None:
    _, _, publisher, _ = drive([answer()])
    request = HandlerWorkLedgerDelegationMirror().handle_payload(
        bodies(publisher)[2],
        completed_topic=False,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )
    assert "call_list=" not in request.rows
