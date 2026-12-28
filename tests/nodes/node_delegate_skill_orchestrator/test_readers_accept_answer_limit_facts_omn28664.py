# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every reader on the way back of a delegation accepts the two answer-limit facts (OMN-28664 AC5).

``answer_limit_tokens`` (which answer limit counted) and ``answer_limit_source`` (who set it)
are accepted by every reader between a Claude backend's answer and the caller's receipt, and no
producer writes them. The fixture beside this file holds a SHA-256 of each message ordinary
answers become, recorded on the merge base from the real Claude backend handler with scripted
callers, so a change of one byte shows.

Exemplar: tests/unit/delegation/test_claude_api_bus_route_omn27099.py.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from omnibase_core.models.lane_work import ModelLaneWorkState

from omnimarket.enums.enum_cost_basis import EnumCostBasis
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
    ModelDelegateSkillResponse,
    delegate_skill_terminal_from_response,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessBackendCallRequest,
    ModelHarnessBackendCallResult,
    ModelHarnessGateVerdict,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    _parse_result,
    terminal_from_result,
)
from omnimarket.nodes.node_delegation_receipt_verdict_compute.models.model_client_terminal import (
    ModelClientTerminal,
)
from omnimarket.nodes.node_lane_work_event_classify_compute.handlers.handler_lane_work_event_classify import (
    HandlerLaneWorkEventClassify,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_claude_api_backend_call as claude_call,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
    ModelLlmDelegationCallResult,
)
from omnimarket.projection.tenant_isolation import (
    HOUSE_TENANT_SLUG,
    HOUSE_TENANT_UUID,
)
from tests.unit.delegation.harness_support_omn26219 import AcceptAllGate, ListCostSink
from tests.unit.delegation.test_claude_api_bus_route_omn27099 import (
    BACKEND,
    CREDITS,
    OVERLAY,
    WITHHELD,
    Caller,
)

pytestmark = pytest.mark.unit

RECORDED = Path(__file__).parent / "fixtures" / "ordinary_claude_answers.json"
FACTS = ("answer_limit_tokens", "answer_limit_source")
PAIR: dict[str, Any] = {"answer_limit_tokens": 7, "answer_limit_source": "caller"}
REQUEST_ID = UUID("00000000-0000-4000-8000-000000000001")


class RejectAllGate:
    def judge(self, *_: object) -> ModelHarnessGateVerdict:
        return ModelHarnessGateVerdict(
            accepted=False, reasons=("invented refusal",), gate_kind="answer_gate"
        )


class ProviderError(Caller):
    """A call that reached the provider and was answered with an error."""

    def call_endpoint(
        self, request: ModelLlmDelegationCallRequest, endpoint_url: str
    ) -> ModelLlmDelegationCallResult:
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=False,
            endpoint_healthy=True,
            failure_class=EnumDelegationFailureClass.MODEL_UNAVAILABLE,
            error_message="invented provider error",
            tokens_in=10,
            tokens_out=0,
            actual_cost_usd=Decimal("0.001"),
            cost_basis=EnumCostBasis.CLOUD_API_COST,
            http_status=500,
        )


class Unpriced(Caller):
    def call_endpoint(
        self, request: ModelLlmDelegationCallRequest, endpoint_url: str
    ) -> ModelLlmDelegationCallResult:
        answered = super().call_endpoint(request, endpoint_url)
        return answered.model_copy(update={"cost_basis": EnumCostBasis.UNKNOWN})


FULL = "credentials_exhausted: slot 1 refused; claude_credit_limit: account one is full"
# name: (gate, caller, request changes, credits failure)
CASES: dict[str, tuple[type, Any, dict[str, Any], bool]] = {
    "accepted": (AcceptAllGate, Caller, {}, False),
    "accepted_routed_class": (
        AcceptAllGate,
        Caller,
        {"task_class": "code_review"},
        False,
    ),
    "accepted_unpriced": (AcceptAllGate, Unpriced, {}, False),
    "rejected_and_charged": (RejectAllGate, Caller, {}, False),
    "provider_error": (AcceptAllGate, ProviderError, {}, False),
    "every_account_full": (AcceptAllGate, lambda: Caller(FULL), {}, False),
    "not_house_tenant": (
        AcceptAllGate,
        Caller,
        {"tenant_slug": "an-invented-tenant"},
        False,
    ),
    "credits_unreadable": (AcceptAllGate, Caller, {}, True),
    "withheld_word": (AcceptAllGate, Caller, {"prompt": f"about {WITHHELD}"}, False),
    "undeclared_class": (AcceptAllGate, Caller, {"task_class": "document"}, False),
}


async def answer_of(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> ModelHarnessBackendCallResult:
    gate, caller, changes, unreadable = CASES[case]
    monkeypatch.setattr(claude_call, "time", SimpleNamespace(monotonic=lambda: 1.0))

    def read() -> Any:
        if unreadable:
            raise RuntimeError("invented")
        return CREDITS

    costs = ListCostSink()
    handler = claude_call.HandlerClaudeApiBackendCall(
        gate=gate(), cost_sink=costs, call=caller(), overlay=OVERLAY, credits=read
    )
    fields: dict[str, Any] = {
        "request_id": REQUEST_ID,
        "task_class": "code_generation",
        "prompt": "Review this invented change.",
        "tenant_slug": HOUSE_TENANT_SLUG,
        "surface": "internal",
        "pinned_backend_id": BACKEND,
        "timeout_seconds": 30,
        "caller_lane": "an-invented-lane",
        **changes,
    }
    result = await handler.handle(ModelHarnessBackendCallRequest(**fields))
    return result


def _digest(message: str) -> str:
    return hashlib.sha256(message.encode()).hexdigest()


def messages_of(result: ModelHarnessBackendCallResult) -> dict[str, str]:
    """Every message the answer becomes on its way back, as the bytes it is sent as."""
    terminal = terminal_from_result(result)
    response = _response_from_result(
        ModelDelegateSkillRequest(
            prompt="Review this invented change.",
            task_type="code_generation",
            correlation_id=REQUEST_ID,
            source="claude-code",
        ),
        terminal,
        tenant_id=str(HOUSE_TENANT_UUID),
        queue_wait_ms=0,
        execution_duration_ms=0,
        budget_evidence=None,
    )
    return {
        "result": result.model_dump_json(),
        "cost_records": json.dumps([a.model_dump_json() for a in result.attempts]),
        "port_terminal": json.dumps(terminal),
        "caller_terminal": delegate_skill_terminal_from_response(
            response
        ).model_dump_json(),
    }


@pytest.mark.parametrize("case", sorted(CASES))
async def test_an_ordinary_answer_is_byte_for_byte_as_recorded(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    got = messages_of(await answer_of(case, monkeypatch))
    assert not any(fact in message for message in got.values() for fact in FACTS)
    recorded = json.loads(RECORDED.read_text())[case]
    assert {name: _digest(message) for name, message in got.items()} == recorded


def _attempt(**extra: Any) -> dict[str, Any]:
    return {
        "request_id": str(REQUEST_ID),
        "attempt": 1,
        "tier": "pinned",
        "backend_id": BACKEND,
        "harness": "claude_api",
        "model_name": "example-model",
        "wall_seconds": 1.0,
        "exit_cause": "completed",
        "accepted": False,
        **extra,
    }


def _result(**extra: Any) -> dict[str, Any]:
    return {
        "request_id": str(REQUEST_ID),
        "status": "rejected",
        "ok": False,
        "attempts": [_attempt(**extra)],
        **extra,
    }


def test_the_attempt_record_and_the_call_result_keep_the_facts() -> None:
    result = ModelHarnessBackendCallResult.model_validate(_result(**PAIR))
    for read in (result, result.attempts[0]):
        assert read.answer_limit_tokens == 7
        assert read.answer_limit_source == "caller"
    record = ModelHarnessAttemptRecord.model_validate(_attempt(**PAIR))
    assert json.loads(record.model_dump_json())["answer_limit_tokens"] == 7


@pytest.mark.parametrize("source", ["caller", "backend", "not_applied"])
def test_every_source_is_read(source: str) -> None:
    pair = PAIR | {"answer_limit_source": source}
    record = ModelHarnessAttemptRecord.model_validate(_attempt(**pair))
    assert record.answer_limit_source == source


def test_the_waiting_port_reads_an_answer_that_carries_the_facts() -> None:
    read = _parse_result(json.dumps(_result(**PAIR)), request_id=REQUEST_ID)
    assert read is not None
    assert read.attempts[0].answer_limit_tokens == 7


def test_a_rejected_charged_answer_keeps_the_facts_of_its_attempt() -> None:
    """The result clears backend and model; the attempt still states the limit."""
    result = ModelHarnessBackendCallResult.model_validate(_result(**PAIR))
    assert result.backend_id is None
    terminal: Any = terminal_from_result(result)
    for read in (
        terminal,
        terminal["attempts"][0],
        terminal["escalation_history"][0],
    ):
        assert {key: read[key] for key in FACTS} == PAIR


def test_the_port_adds_no_fact_to_a_terminal_that_has_none() -> None:
    terminal = terminal_from_result(
        ModelHarnessBackendCallResult.model_validate(_result())
    )
    assert not any(fact in json.dumps(terminal) for fact in FACTS)


def test_the_lane_work_classifier_reads_a_result_that_carries_the_facts() -> None:
    state = ModelLaneWorkState.model_construct(
        workflow_id="w", change=None, seq=1, outstanding_action_ids=("a",)
    )
    with patch.object(HandlerLaneWorkEventClassify, "_build") as build:
        HandlerLaneWorkEventClassify()._delegation(
            _result(**PAIR) | {"status": "refused"}, state, "key"
        )
    assert "does not parse" not in str(build.call_args)


_ANSWERED: dict[str, Any] = {
    "status": "completed",
    "correlation_id": str(REQUEST_ID),
    "task_type": "code_generation",
    "quality_gate_passed": True,
}
_RUNG: dict[str, Any] = {
    "tier": "pinned",
    "backend_id": BACKEND,
    "model_id": "example-model",
    "quality_gate_passed": True,
}
RECEIPT_READERS: list[tuple[type[ModelDelegateSkillResponse], dict[str, Any]]] = [
    (ModelDelegateSkillResponse, {}),
    (ModelDelegateSkillCompleted, {}),
    (
        ModelDelegateSkillFailed,
        {
            "status": "failed",
            "quality_gate_passed": False,
            "terminal_failure_cause": "provider_error",
        },
    ),
    (ModelDelegateSkillTerminalProjection, {}),
    (
        ModelClientTerminal,
        {
            "admitted": True,
            "effective_mode": "required",
            "client_call_key": "0" * 64,
            "request_fingerprint": "0" * 64,
        },
    ),
]


@pytest.mark.parametrize(("reader", "extra"), RECEIPT_READERS)
def test_a_receipt_reader_accepts_the_facts_and_emits_none(
    reader: type[ModelDelegateSkillResponse], extra: dict[str, Any]
) -> None:
    plain = _ANSWERED | extra | {"attempts": [_RUNG]}
    carrying = _ANSWERED | extra | PAIR | {"attempts": [_RUNG | PAIR]}
    read = reader.model_validate(carrying)
    # The projection stamps its own read time, which is not part of the message.
    clock = {"emitted_at"}
    assert read.model_dump_json(exclude=clock) == reader.model_validate(
        plain
    ).model_dump_json(exclude=clock)
    assert not any(fact in read.model_dump_json() for fact in FACTS)


def test_the_attempt_of_a_receipt_accepts_the_facts_and_emits_none() -> None:
    read = ModelDelegateSkillAttemptRecord.model_validate(_RUNG | PAIR)
    assert not any(fact in read.model_dump_json() for fact in FACTS)


BAD_PAIRS: list[dict[str, Any]] = [
    PAIR | {"answer_limit_tokens": bad} for bad in (True, 1.0, 1.5, "5", 0, -1)
] + [
    PAIR | {"answer_limit_source": "somebody"},
    {"answer_limit_tokens": 7},
    {"answer_limit_source": "caller"},
]


@pytest.mark.parametrize("bad", BAD_PAIRS)
def test_every_reading_model_refuses_a_bad_or_half_pair(
    bad: dict[str, Any],
) -> None:
    readers: list[tuple[Any, dict[str, Any]]] = [
        (ModelHarnessAttemptRecord, _attempt(**bad)),
        (ModelHarnessBackendCallResult, _result() | bad),
        (ModelDelegateSkillAttemptRecord, _RUNG | bad),
        (ModelDelegateSkillResponse, _ANSWERED | {"attempts": [_RUNG]} | bad),
    ]
    for reader, data in readers:
        with pytest.raises(ValueError, match="answer_limit"):
            reader.model_validate(data)
