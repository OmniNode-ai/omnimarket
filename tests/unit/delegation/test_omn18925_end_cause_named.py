# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A run that ends badly names what ended it (OMN-18925 AC30).

A routing refusal states its own code and no attempt. A run cut by its request
time limit names that limit and the model that ran last.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire.model_delegation_failed import (
    ModelDelegationFailed,
)
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)
from pydantic import BaseModel

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
    _flatten_terminal_payload,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)
from tests.unit.delegation.test_omn18925_request_time_limit import (
    _decision,
    _intent,
    _request,
    _route,
)
from tests.unit.nodes.node_delegate_skill_orchestrator.test_runtime_dispatch_port import (
    _CapturingEventBus,
    _runtime_dispatch_config,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.usefixtures("stub_provider_quota_reader"),
]


class _Port:
    def __init__(self, result: dict[str, object]) -> None:
        self._result = result

    async def dispatch(self, **_: object) -> dict[str, object]:
        return dict(self._result)


def _skill_request(**fields: object) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="summarize the facts",
        task_type="document",
        source="claude-code",
        correlation_id=uuid4(),
        **fields,
    )


def _row(terminal: BaseModel) -> list[str]:
    projection = ModelDelegateSkillTerminalProjection.from_payload(
        terminal.model_dump(mode="json")
    )
    return HandlerWorkLedgerDelegationMirror().handle(projection).rows.split(" | ")


async def _served(terminal: ModelDelegationFailed) -> BaseModel:
    """The orchestrator's terminal as the deployed path reads it back."""
    result = {
        **_flatten_terminal_payload(terminal.model_dump(mode="json")),
        "status": "failed",
        "error_message": terminal.failure_reason,
    }
    return await HandlerDelegateSkill(dispatch_port=_Port(result)).handle(
        _skill_request()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_class", "failure_code", "failure_reason", "code"),
    [
        (
            "CustomerKeyRefusedError",
            "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
            "[ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT] no provider key is registered",
            "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT",
        ),
        (
            "ProtocolConfigurationError",
            "ONEX_CORE_041_INVALID_CONFIGURATION",
            "[ONEX_CORE_041_INVALID_CONFIGURATION] backend_pin_refused: "
            "Caller-pinned backend_id='cloud-glm' is not routable",
            "backend_pin_refused",
        ),
    ],
)
async def test_a_routing_refusal_names_its_code_and_no_attempt(
    failure_class: str, failure_code: str, failure_reason: str, code: str
) -> None:
    request = _request(limit_s=180, age_s=0)
    handler = HandlerDelegationWorkflow(workflows={})
    handler.handle_delegation_request(request)

    events = handler.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=request.correlation_id,
            origin_topic=TOPIC_ID_ROUTING_REQUEST,
            failure_class=failure_class,
            failure_code=failure_code,
            failure_reason=failure_reason,
            retryable=False,
        )
    )
    (terminal,) = [e for e in events if isinstance(e, ModelDelegationFailed)]

    assert terminal.attempts_count == 0
    assert terminal.terminal_failure_cause is None
    assert terminal.terminal_failure_reason == f"{failure_class}: {code}"

    ending = await _served(terminal)
    assert ending.attempts_count == 0
    assert ending.terminal_failure_cause.value == "refused_before_dispatch"
    cells = _row(ending)
    assert "reason=refused_before_dispatch" in cells
    assert f"refusal_code={quote(f'{failure_class}: {code}', safe='-_.')}" in cells


@pytest.mark.asyncio
async def test_an_option_the_deployed_path_lacks_is_a_refusal_with_no_attempt() -> None:
    bus = _CapturingEventBus()
    port = RuntimeDelegationDispatchPort(
        event_bus=bus, config=_runtime_dispatch_config()
    )

    ending = await HandlerDelegateSkill(dispatch_port=port).handle(
        _skill_request(no_escalation=True, backend_id="local-coder")
    )

    assert bus.published == []
    assert ending.attempts_count == 0
    assert ending.terminal_failure_cause.value == "refused_before_dispatch"
    assert ending.terminal_failure_reason == "dispatch_option_unsupported"
    assert "no_escalation" in ending.error_message
    assert "refusal_code=dispatch_option_unsupported" in _row(ending)


@pytest.mark.asyncio
async def test_a_probe_ladder_on_the_deployed_path_raises_the_typed_refusal() -> None:
    port = RuntimeDelegationDispatchPort(
        event_bus=_CapturingEventBus(), config=_runtime_dispatch_config()
    )

    with pytest.raises(ValueError, match="probe ladder") as refused:
        await port.dispatch(
            prompt="say hello",
            task_type="document",
            correlation_id=uuid4(),
            max_tokens=None,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=180,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            probe_ladder=object(),
        )

    assert getattr(refused.value, "refusal_code", None) == "dispatch_option_unsupported"


def _cut_run(
    monkeypatch: pytest.MonkeyPatch, *, another_tier: bool
) -> ModelDelegationFailed:
    """model-a answers badly, model-b runs out the request's time limit."""
    monkeypatch.setattr(
        HandlerDelegationWorkflow,
        "_decide_escalation",
        lambda *_args, **_kwargs: SimpleNamespace(
            can_escalate=True,
            next_tier_name="cheap_cloud",
            terminal_failure_reason=None,
        ),
    )
    request = _request(limit_s=180, age_s=0)
    handler, events = _route(request)
    workflow = handler._workflows[request.correlation_id]

    def fail(events: list[object], model: str, tokens: int) -> list[object]:
        return list(
            handler.handle_inference_response(
                ModelInferenceResponseData(
                    correlation_id=request.correlation_id,
                    inference_attempt_id=_intent(events).inference_attempt_id,
                    content="",
                    model_used=model,
                    prompt_tokens=tokens,
                    completion_tokens=tokens,
                    error_message="provider call timed out after 50.0s "
                    "against a resolved timeout of 50.0s",
                )
            )
        )

    fail(events, "model-a", 7)
    second = _decision(request).model_copy(
        update={"selected_model": "model-b", "selected_backend_id": uuid4()}
    )
    events = list(handler.handle_routing_decision(second))
    assert workflow.request is not None
    workflow.request = workflow.request.model_copy(
        update={"emitted_at": datetime.now(UTC) - timedelta(seconds=200)}
    )
    if not another_tier:
        monkeypatch.setattr(
            HandlerDelegationWorkflow,
            "_decide_escalation",
            lambda *_args, **_kwargs: SimpleNamespace(
                can_escalate=False,
                next_tier_name=None,
                terminal_failure_reason="max_escalations_reached",
            ),
        )
    events = fail(events, "model-b", 0)
    if another_tier:
        events = list(handler.handle_routing_decision(_decision(request)))
    (terminal,) = [e for e in events if isinstance(e, ModelDelegationFailed)]
    return terminal


@pytest.mark.asyncio
@pytest.mark.parametrize("another_tier", [True, False])
async def test_a_cut_at_the_request_limit_names_the_limit_and_the_last_model(
    monkeypatch: pytest.MonkeyPatch, another_tier: bool
) -> None:
    terminal = _cut_run(monkeypatch, another_tier=another_tier)

    assert terminal.model_used == "model-b"
    assert "request time limit of 180s passed" in terminal.failure_reason

    ending = await _served(terminal)
    assert ending.model_name == "model-b"
    assert "time_limit_seconds=180" in _row(ending)


_VETO_STOP = "repeated_deterministic_floor"
_NO_TIER_STOP = (
    "no_higher_tier_available: task_class='code_generation' current_tier='local'; "
    "next tier 'cheap_cloud' has no routable backend"
)
_PASSED_OVER = [
    {
        "tier": "local",
        "backend_id": "local-second",
        "model_id": "model-b",
        "rule": "last_test_failed",
        "reason": "local model model-b skipped: it failed its last test",
    },
    {
        "tier": "cheap_cloud",
        "backend_id": "cloud-first",
        "model_id": "model-c",
        "reason": "rung skipped before dispatch: 1.0s left",
    },
]


def _handed_back_result(**extra: object) -> dict[str, object]:
    return {
        "status": "failed",
        "error_message": "the answer did not parse",
        "escalation_count": 0,
        "attempts_count": 1,
        "attempts": [
            {
                "tier": "local",
                "backend_id": "local-first",
                "model_id": "model-a",
                "quality_gate_passed": False,
                "acceptance_decision": "terminate",
                "acceptance_reason": "deterministic_floor_failed",
            }
        ],
        **extra,
    }


async def _ended(result: dict[str, object]) -> BaseModel:
    return await HandlerDelegateSkill(dispatch_port=_Port(result)).handle(
        _skill_request()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [_VETO_STOP, _NO_TIER_STOP])
async def test_a_handed_back_run_keeps_the_ladders_stop_reason(stop: str) -> None:
    ending = await _ended(_handed_back_result(terminal_failure_reason=stop))

    assert ending.terminal_failure_cause.value == "returned_to_caller"
    assert ending.terminal_failure_reason == "quality_veto"
    assert f"no further model asked: {stop}" in ending.error_message


@pytest.mark.asyncio
async def test_a_handed_back_run_names_each_rung_passed_over_and_its_rule() -> None:
    ending = await _ended(
        _handed_back_result(
            terminal_failure_reason=_VETO_STOP, skipped_rungs=_PASSED_OVER
        )
    )

    assert (
        "rungs passed over: local/local-second (last_test_failed): "
        "local model model-b skipped: it failed its last test | "
        "cheap_cloud/cloud-first: rung skipped before dispatch: 1.0s left"
    ) in ending.error_message


@pytest.mark.asyncio
async def test_a_run_no_rung_could_take_names_the_rungs_passed_over() -> None:
    ending = await _ended(
        _handed_back_result(
            attempts=[],
            attempts_count=0,
            terminal_failure_reason="no_rung_reachable",
            skipped_rungs=_PASSED_OVER,
        )
    )

    assert ending.terminal_failure_cause.value == "returned_to_caller"
    assert "no further model asked: no_rung_reachable" in ending.error_message
    assert "local/local-second (last_test_failed)" in ending.error_message


@pytest.mark.asyncio
async def test_a_handed_back_run_with_no_stated_stop_invents_none() -> None:
    ending = await _ended(_handed_back_result())

    assert "no further model asked" not in ending.error_message
    assert "rungs passed over" not in ending.error_message


@pytest.mark.asyncio
async def test_a_completed_run_with_rungs_passed_over_has_no_error_message() -> None:
    ending = await _ended(
        {
            "status": "completed",
            "content": "the facts, summarized",
            "attempts_count": 1,
            "attempts": [
                {
                    "tier": "cheap_cloud",
                    "backend_id": "cloud-first",
                    "model_id": "model-c",
                    "quality_gate_passed": True,
                    "acceptance_decision": "accept",
                }
            ],
            "skipped_rungs": _PASSED_OVER,
        }
    )

    assert ending.terminal_failure_cause is None
    assert ending.error_message == ""
