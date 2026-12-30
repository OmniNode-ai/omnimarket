# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one decision: does this snapshot's answer act (OMN-28661)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_delegated_code_edit_orchestrator.handlers.handler_delegate_answer import (
    HandlerDelegateAnswer,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegate_answer import (
    ModelDelegateAnswerRequest,
    ModelDelegateAnswerVerdict,
)

pytestmark = pytest.mark.unit

_RUN = "aaaaaaaa-1111-4222-8333-444444444444"
_CID = "7c0d5b52-1f3e-4a6b-9a52-0d3c9f1e8a11"
_OTHER = "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"
_TEXT = '{"actions": []}\n'


def _document() -> dict[str, Any]:
    return {
        "run_id": _RUN,
        "correlation_id": _CID,
        "status": "success",
        "receipt": {
            "run_id": _RUN,
            "correlation_id": _CID,
            "result": {
                "wire_correlation_id": _CID,
                "terminal_payload": {
                    "envelope_id": "ffffffff-1111-4222-8333-444444444444",
                    "correlation_id": _CID,
                    "payload": {"correlation_id": _CID, "response": _TEXT},
                },
            },
        },
    }


def _payload(document: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = document["receipt"]["result"]["terminal_payload"]["payload"]
    return found


def judge(
    document: dict[str, Any] | str,
    *,
    data: bytes = _TEXT.encode(),
    exit_code: int = 0,
    correlation_id: str = _CID,
) -> ModelDelegateAnswerVerdict:
    text = document if isinstance(document, str) else json.dumps(document)
    return HandlerDelegateAnswer().handle(
        ModelDelegateAnswerRequest(
            run_id=_RUN,
            correlation_id=correlation_id,
            exit_code=exit_code,
            receipt_text=text,
            result_bytes=data,
        )
    )


def _refused(verdict: ModelDelegateAnswerVerdict, word: str) -> None:
    assert not verdict.acts, word
    assert verdict.text == "", word
    assert word in verdict.reason, verdict.reason


def test_a_matching_answer_of_this_run_acts() -> None:
    verdict = judge(_document())
    assert verdict.acts, verdict.reason
    assert verdict.text == _TEXT


def test_the_bare_and_handler_result_and_self_carriers_act() -> None:
    bare = _document()
    bare["receipt"]["result"] = {"terminal_payload": {"response": _TEXT}}
    handler = _document()
    handler["receipt"]["result"] = {"handler_result": {"response": _TEXT}}
    itself = _document()
    itself["receipt"]["result"] = {"correlation_id": _CID, "response": _TEXT}
    for document in (bare, handler, itself):
        assert judge(document).acts, document


def test_an_empty_printed_correlation_id_is_judged_against_the_receipt() -> None:
    assert judge(_document(), correlation_id="").acts
    document = _document()
    _payload(document)["correlation_id"] = _OTHER
    _refused(judge(document, correlation_id=""), "correlation")


@pytest.mark.parametrize(
    "path",
    [
        ("correlation_id",),
        ("receipt", "correlation_id"),
        ("receipt", "result", "wire_correlation_id"),
        ("receipt", "result", "terminal_payload", "correlation_id"),
        ("receipt", "result", "terminal_payload", "payload", "correlation_id"),
    ],
)
def test_each_correlation_level_must_be_this_runs(path: tuple[str, ...]) -> None:
    document = _document()
    holder: dict[str, Any] = document
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = _OTHER
    _refused(judge(document), "correlation")


@pytest.mark.parametrize("path", [("run_id",), ("receipt", "run_id")])
def test_each_run_id_must_be_this_run(path: tuple[str, ...]) -> None:
    document = _document()
    holder: dict[str, Any] = document
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = _OTHER
    _refused(judge(document), "run")


def test_a_second_carrier_of_another_run_refuses() -> None:
    document = _document()
    document["receipt"]["result"]["handler_result"] = {
        "correlation_id": _OTHER,
        "response": _TEXT,
    }
    _refused(judge(document), "correlation")


def test_two_carriers_with_different_graded_responses_refuse() -> None:
    document = _document()
    document["receipt"]["result"]["handler_result"] = {"response": "other"}
    _refused(judge(document), "graded")


def test_the_envelope_id_is_not_compared() -> None:
    document = _document()
    document["receipt"]["result"]["terminal_payload"]["envelope_id"] = _OTHER
    assert judge(document).acts


@pytest.mark.parametrize("exit_code", [1, 2, -9, 75])
def test_a_non_zero_exit_refuses_a_successful_receipt(exit_code: int) -> None:
    _refused(judge(_document(), exit_code=exit_code), f"exited {exit_code}")


@pytest.mark.parametrize(
    "data",
    [b"other", _TEXT.strip().encode(), _TEXT.replace("\n", "\r\n").encode()],
    ids=["replaced", "trailing newline", "crlf"],
)
def test_a_text_that_is_not_the_graded_response_refuses(data: bytes) -> None:
    _refused(judge(_document(), data=data), "graded")


def test_the_same_line_ends_on_both_sides_act() -> None:
    document = _document()
    _payload(document)["response"] = "a\r\nb\n"
    verdict = judge(document, data=b"a\r\nb\n")
    assert verdict.acts, verdict.reason
    assert verdict.text == "a\r\nb\n"


def test_bytes_that_are_not_utf8_refuse() -> None:
    _refused(judge(_document(), data=_TEXT.encode() + b"\xff"), "UTF-8")


@pytest.mark.parametrize("response", [None, 7, {"a": 1}])
def test_no_graded_response_refuses(response: object) -> None:
    document = _document()
    if response is None:
        del _payload(document)["response"]
    else:
        _payload(document)["response"] = response
    _refused(judge(document), "no graded response")


@pytest.mark.parametrize("text", ["not json", "[]", "null"])
def test_an_unreadable_receipt_refuses(text: str) -> None:
    _refused(judge(text), "receipt")


def test_quality_refusals_are_named_and_do_not_stop_the_answer() -> None:
    document = _document()
    _payload(document).update(
        quality_gate_passed=False,
        failed_acceptance_criteria=["one"],
        quality_gates_failed=["two"],
    )
    verdict = judge(document)
    assert verdict.acts
    assert verdict.refused_by == ("one", "two")


def test_a_refused_answer_still_names_its_quality_refusals() -> None:
    document = _document()
    _payload(document).update(quality_gate_passed=False, quality_gates_failed=["g"])
    verdict = judge(document, exit_code=1)
    assert not verdict.acts
    assert verdict.refused_by == ("g",)
