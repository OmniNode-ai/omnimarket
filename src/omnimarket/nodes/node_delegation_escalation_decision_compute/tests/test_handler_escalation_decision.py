# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Tests for HandlerEscalationDecision — pure deterministic escalation/tier decision.

OMN-13476: covers the contract's escalation cases — tier-ladder progression,
max-attempts -> escalate-no-more, refusal/non-retryable -> terminate,
quality-gate-fail -> escalate, success -> no-escalate (not this handler's path,
asserted via the orchestrator delegation), and ladder-exhaustion -> terminate.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_core.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass as CoreDelegationFailureClass,
)
from omnibase_core.enums.enum_delegation_traffic_class import (
    EnumDelegationTrafficClass,
)
from omnibase_core.models.delegation.wire import (
    ModelDelegationFailed,
    ModelDelegationProvenance,
    ModelDelegationRequest,
    ModelInferenceResponseData,
    ModelRoutingIntent,
)
from pydantic import BaseModel, ValidationError

from omnimarket.delegation.rubric.attempt_verdict import apply_measured_rubric
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.events import emit_effect_topic_publisher
from omnimarket.handlers.routing import repeated_floor
from omnimarket.handlers.routing.task_class_contract_path import (
    TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH,
)
from omnimarket.inference import provider_quota_state
from omnimarket.inference.task_class_authority import load_task_class_authority
from omnimarket.models.delegation.model_earlier_model_attempt import (
    ModelEarlierModelAttempt,
)
from omnimarket.models.delegation.model_escalation_transitions import (
    EnumEscalationCause,
    EnumMoveKind,
    EnumTransitionKind,
)
from omnimarket.models.delegation.model_transition_decision import (
    ModelTransitionDecisionRequest,
)
from omnimarket.models.delegation.wire.model_probe_ladder import (
    PROBE_LADDER_SOURCE_SURFACE,
    ModelProbeLadder,
    ModelProbeRung,
)
from omnimarket.models.delegation.wire.model_quality_gate import (
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.models.delegation.wire.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.models.routing.model_escalation_decision_request import (
    ModelEscalationDecisionRequest,
)
from omnimarket.models.routing.model_escalation_decision_result import (
    ModelEscalationDecisionResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as local_dispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.stub_probe_transport import (
    StubProbeReply,
    StubProbeTransport,
)
from omnimarket.nodes.node_delegation_escalation_decision_compute.handlers.handler_escalation_decision import (
    HandlerEscalationDecision,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as hw,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    TaskClassTransitionsError,
    resolve_task_class_transitions,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)


@pytest.fixture(autouse=True)
def published(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every event a dispatch would publish, kept here.

    Tests beside a node do not inherit ``tests/conftest.py``. Without this, each
    run on a machine with a bus puts its stand-in delegations on that bus as
    failed runs.
    """
    delivered: list[dict[str, Any]] = []

    def record(_publisher: object, **event: Any) -> bool:
        delivered.append(event)
        return True

    monkeypatch.setattr(
        emit_effect_topic_publisher.EmitEffectTopicPublisher, "publish", record
    )
    return delivered


def _req(**overrides: object) -> ModelEscalationDecisionRequest:
    base: dict[str, object] = {
        "escalation_count": 0,
        "max_escalation_attempts": 2,
        "current_tier_name": "local",
        "error_retryable": True,
        "next_tier_name": "cheap_cloud",
        "non_retryable_reason": "non_retryable_inference_response",
        "no_higher_tier_reason": None,
    }
    base.update(overrides)
    return ModelEscalationDecisionRequest.model_validate(base)


@pytest.mark.unit
class TestTierLadderProgression:
    def test_quality_gate_fail_escalates_to_next_tier(self) -> None:
        # quality-gate-fail path: error_retryable=True, a routable next tier.
        result = HandlerEscalationDecision().handle(
            _req(current_tier_name="local", next_tier_name="cheap_cloud")
        )
        assert result.can_escalate is True
        assert result.next_tier_name == "cheap_cloud"
        assert result.terminal_failure_reason is None

    def test_progression_advances_through_ladder(self) -> None:
        # second rung: local -> cheap_cloud already done, now cheap_cloud -> claude.
        result = HandlerEscalationDecision().handle(
            _req(
                escalation_count=1,
                current_tier_name="cheap_cloud",
                next_tier_name="claude",
            )
        )
        assert result.can_escalate is True
        assert result.next_tier_name == "claude"


@pytest.mark.unit
class TestMaxAttemptsTerminates:
    def test_at_max_attempts_does_not_escalate(self) -> None:
        result = HandlerEscalationDecision().handle(
            _req(escalation_count=2, max_escalation_attempts=2)
        )
        assert result.can_escalate is False
        assert result.terminal_failure_reason == "max_escalation_attempts_reached"
        assert result.next_tier_name is None

    def test_over_max_attempts_does_not_escalate(self) -> None:
        result = HandlerEscalationDecision().handle(
            _req(escalation_count=5, max_escalation_attempts=2)
        )
        assert result.can_escalate is False
        assert result.terminal_failure_reason == "max_escalation_attempts_reached"

    def test_budget_check_precedes_tier_resolution(self) -> None:
        # Even with a routable next tier, an exhausted budget terminates.
        result = HandlerEscalationDecision().handle(
            _req(
                escalation_count=2,
                max_escalation_attempts=2,
                next_tier_name="claude",
            )
        )
        assert result.can_escalate is False
        assert result.terminal_failure_reason == "max_escalation_attempts_reached"


@pytest.mark.unit
class TestNonRetryableTerminates:
    def test_non_retryable_error_terminates_with_supplied_reason(self) -> None:
        result = HandlerEscalationDecision().handle(
            _req(
                error_retryable=False,
                non_retryable_reason="non_retryable_inference_response",
                next_tier_name="claude",
            )
        )
        assert result.can_escalate is False
        assert result.terminal_failure_reason == "non_retryable_inference_response"
        assert result.next_tier_name is None

    def test_non_retryable_precedes_budget_and_tier(self) -> None:
        # Non-retryable wins even with budget and a routable tier available.
        result = HandlerEscalationDecision().handle(
            _req(
                error_retryable=False,
                escalation_count=0,
                max_escalation_attempts=99,
                next_tier_name="claude",
                non_retryable_reason="empty_choices_array",
            )
        )
        assert result.terminal_failure_reason == "empty_choices_array"


@pytest.mark.unit
class TestLadderExhaustionTerminates:
    def test_no_higher_tier_terminates_with_precise_reason(self) -> None:
        result = HandlerEscalationDecision().handle(
            _req(
                next_tier_name=None,
                no_higher_tier_reason="no_higher_tier_available: claude excluded",
            )
        )
        assert result.can_escalate is False
        assert (
            result.terminal_failure_reason
            == "no_higher_tier_available: claude excluded"
        )

    def test_no_higher_tier_without_reason_raises(self) -> None:
        with pytest.raises(ValueError, match="no_higher_tier_reason"):
            HandlerEscalationDecision().handle(
                _req(next_tier_name=None, no_higher_tier_reason=None)
            )


@pytest.mark.unit
class TestCurrentTierUnknownTerminates:
    def test_current_tier_none_terminates(self) -> None:
        result = HandlerEscalationDecision().handle(
            _req(current_tier_name=None, next_tier_name="claude")
        )
        assert result.can_escalate is False
        assert result.terminal_failure_reason == "current_tier_unknown"


@pytest.mark.unit
class TestDeterminismAndPurity:
    def test_same_input_same_output(self) -> None:
        handler = HandlerEscalationDecision()
        req = _req()
        first = handler.handle(req)
        second = handler.handle(req)
        assert first == second

    def test_result_is_frozen(self) -> None:
        result = HandlerEscalationDecision().handle(_req())
        with pytest.raises(ValidationError):
            result.can_escalate = False  # type: ignore[misc]


@pytest.mark.unit
class TestResultModelInvariant:
    def test_escalate_requires_next_tier(self) -> None:
        with pytest.raises(ValidationError):
            ModelEscalationDecisionResult(
                can_escalate=True,
                next_tier_name=None,
                terminal_failure_reason=None,
            )

    def test_terminate_requires_reason(self) -> None:
        with pytest.raises(ValidationError):
            ModelEscalationDecisionResult(
                can_escalate=False,
                next_tier_name=None,
                terminal_failure_reason=None,
            )

    def test_escalate_rejects_terminal_reason(self) -> None:
        with pytest.raises(ValidationError):
            ModelEscalationDecisionResult(
                can_escalate=True,
                next_tier_name="claude",
                terminal_failure_reason="oops",
            )


# ---------------------------------------------------------------------------
# OMN-21213: the declared transition table, decided here on both paths.
# ---------------------------------------------------------------------------

_CONTRACT = Path(TASK_CLASS_CONTRACT_PACKAGED_DEFAULT_PATH)
_LISTS = {
    "retry_on": EnumTransitionKind.RETRY,
    "move_on": EnumTransitionKind.MOVE,
    "skip_on": EnumTransitionKind.SKIP,
    "terminate_on": EnumTransitionKind.TERMINATE,
}
# A stub rung for each cause the node raises itself: what the rung did, and
# the run state that turns it into that cause.
_RAISED_BY_THE_NODE: dict[EnumEscalationCause, dict[str, object]] = {
    EnumEscalationCause.RETRY_BUDGET_SPENT: {
        "cause": EnumEscalationCause.TRANSIENT_PROVIDER_ERROR,
        "retries_on_rung": 1,
        "rung_retry_budget": 1,
    },
    EnumEscalationCause.PINNED_BACKEND_FAILED: {
        "cause": EnumEscalationCause.RATE_LIMITED,
        "pinned": True,
    },
    EnumEscalationCause.ESCALATION_LIMIT: {
        "cause": EnumEscalationCause.RATE_LIMITED,
        "escalation_count": 2,
        "max_escalations": 2,
    },
    EnumEscalationCause.LADDER_EXHAUSTED: {
        "cause": EnumEscalationCause.RATE_LIMITED,
        "next_rung_available": False,
    },
}


def _declared() -> list[tuple[str, str, EnumEscalationCause]]:
    raw = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return [
        (task_class, list_name, EnumEscalationCause(cause))
        for task_class, entry in raw["task_classes"].items()
        for list_name in _LISTS
        for cause in entry["transitions"][list_name]
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("task_class", "list_name", "cause"),
    _declared(),
    ids=lambda value: getattr(value, "value", value),
)
def test_transition_table_each_declared_cause_yields_its_transition(
    task_class: str, list_name: str, cause: EnumEscalationCause
) -> None:
    transitions = resolve_task_class_transitions(task_class)
    produced = _RAISED_BY_THE_NODE.get(
        cause,
        {
            "cause": cause,
            "rung_retry_budget": 1 if list_name == "retry_on" else 0,
        },
    )

    decision = HandlerEscalationDecision().decide_transition(
        ModelTransitionDecisionRequest.model_validate(
            {"transitions": transitions, **produced}
        )
    )

    assert decision.kind is _LISTS[list_name]
    assert decision.cause is cause
    if decision.kind is EnumTransitionKind.MOVE:
        assert decision.move_kind is EnumMoveKind.TIER_CLIMB
    else:
        assert decision.move_kind is None


def _bind_contract(monkeypatch: pytest.MonkeyPatch, copy: Path) -> None:
    """Have the routing authority read ``copy`` instead of its cached contract."""
    monkeypatch.setattr(
        routing,
        "_get_task_class_contract",
        lambda: yaml.safe_load(copy.read_text(encoding="utf-8")),
    )


@pytest.mark.unit
@pytest.mark.parametrize("list_name", list(_LISTS))
def test_missing_lists_refuse_to_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, list_name: str
) -> None:
    raw = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    entry = raw["task_classes"]["research"]
    entry["transitions"] = {
        name: causes
        for name, causes in entry["transitions"].items()
        if name != list_name
    }
    copy = tmp_path / "task_class_contracts.v1.yaml"
    copy.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValueError, match=list_name):
        load_task_class_authority(copy)
    _bind_contract(monkeypatch, copy)
    with pytest.raises(TaskClassTransitionsError, match=list_name):
        resolve_task_class_transitions("research")


@pytest.mark.unit
def test_missing_lists_refuse_when_the_whole_block_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    del raw["task_classes"]["research"]["transitions"]
    copy = tmp_path / "task_class_contracts.v1.yaml"
    copy.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="transitions"):
        load_task_class_authority(copy)
    _bind_contract(monkeypatch, copy)
    with pytest.raises(TaskClassTransitionsError, match="refuses to load"):
        resolve_task_class_transitions("research")


# A stub rung on each path. ``bus`` drives the orchestrator's workflow handler
# with a failed provider call or a gate verdict; ``local`` drives the in-process
# port over a two-rung probe ladder answered by the stub transport.
_FIRST = "http://127.0.0.1:41011/v1/chat/completions"
_SECOND = "http://127.0.0.1:41012/v1/chat/completions"
_GOOD_ANSWER = (
    "### ANSWER\nAccording to Smith (2020) and the theorem in section 3, the "
    "tradeoff is significant because the evidence shows X; therefore we conclude "
    "Y. See references [12] for the methodical analysis and the risk profile this "
    "approach carries in practice."
)
_DOCTOR = ModelDelegationProvenance(
    source="claude-code",
    traffic_class=EnumDelegationTrafficClass.SYNTHETIC,
    source_surface=PROBE_LADDER_SOURCE_SURFACE,
)
# What a provider call that failed with each cause looks like on each path.
_FAILED_CALL: dict[EnumEscalationCause, tuple[str, StubProbeReply]] = {
    EnumEscalationCause.RATE_LIMITED: (
        "provider http 429: rate limit exceeded",
        StubProbeReply.rate_limited(),
    ),
    EnumEscalationCause.RUNG_TIMEOUT: (
        "request timed out",
        StubProbeReply(failure_class=EnumDelegationFailureClass.TIMEOUT),
    ),
    EnumEscalationCause.RETRY_BUDGET_SPENT: (
        "provider http 503: upstream unavailable",
        StubProbeReply(
            failure_class=EnumDelegationFailureClass.MODEL_UNAVAILABLE,
            http_status=503,
        ),
    ),
    EnumEscalationCause.NON_RETRYABLE_FAILURE: (
        "provider_billing: account cannot fund the call",
        StubProbeReply(failure_class=EnumDelegationFailureClass.INVALID_JSON),
    ),
}


@dataclass
class _PathRun:
    """What one path did after its first rung: the transition and the calls."""

    kind: EnumTransitionKind
    cause: str
    calls: int
    terminal_reason: str | None = None


def _ladder(task_type: str) -> ModelProbeLadder:
    del task_type
    return ModelProbeLadder(
        rungs=(
            ModelProbeRung(
                backend_id="probe-first", model_id="stub-a", endpoint_ref=_FIRST
            ),
            ModelProbeRung(
                backend_id="probe-second", model_id="stub-b", endpoint_ref=_SECOND
            ),
        )
    )


@dataclass
class _EditedTransport(StubProbeTransport):
    """The stub transport, with fields of the answer to one numbered call set."""

    edits: dict[int, dict[str, object]] = field(default_factory=dict)

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        result = super().__call__(request)
        return result.model_copy(update=self.edits.get(len(self.calls), {}))


def _local_run(
    tmp_path: Path,
    task_type: str,
    first: StubProbeReply,
    second: StubProbeReply,
    edits: dict[int, dict[str, object]] | None = None,
) -> tuple[dict[str, Any], StubProbeTransport]:
    transport = _EditedTransport(
        replies={_FIRST: first, _SECOND: second}, edits=edits or {}
    )
    port = LocalDelegationDispatchPort(
        effect_handler=transport,
        evidence_db_path=tmp_path / "delegation.sqlite",
        effect_process_boundary=False,
    )
    result: dict[str, Any] = asyncio.run(
        port.dispatch(
            prompt="explain the tradeoff",
            task_type=task_type,
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=240,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            provenance=_DOCTOR,
            probe_ladder=_ladder(task_type),
        )
    )
    return result, transport


def _local_first_rung(
    tmp_path: Path, task_type: str, first: StubProbeReply, second: StubProbeReply
) -> _PathRun:
    result, transport = _local_run(tmp_path, task_type, first, second)
    transition = result["attempts"][0]["transition"]
    return _PathRun(
        kind=EnumTransitionKind(transition["kind"]),
        cause=transition["cause"],
        calls=len(transport.calls),
        terminal_reason=None if result["status"] == "completed" else "failed",
    )


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> hw.HandlerDelegationWorkflow:
    # Node-local tests do not inherit tests/conftest.py's ambient-tenant
    # isolation. This fixture has no tenant registry and names no tenant.
    monkeypatch.delenv("ONEX_TENANT_ID", raising=False)
    monkeypatch.setattr(
        provider_quota_state,
        "resolve_provider_quota_reader",
        lambda **_: provider_quota_state.StaticProviderQuotaReader(()),
    )
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_a, **_k: "cheap_cloud")
    # This fixture declares two tiers and no same-tier sibling. Do not let the
    # host's installed backend overlay add an unmodelled third responder.
    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", lambda *_a, **_k: None)
    return hw.HandlerDelegationWorkflow(workflows={})


def _bus_route(
    handler: hw.HandlerDelegationWorkflow,
    task_type: str,
    tier: str = "local",
    prompt: str = "explain the tradeoff",
) -> UUID:
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt=prompt,
            task_type=task_type,
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    _bus_decision(handler, cid, task_type, tier)
    return cid


def _bus_decision(
    handler: hw.HandlerDelegationWorkflow,
    cid: UUID,
    task_type: str,
    tier: str,
    model: str = "fixture-model",
) -> None:
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type=task_type,
            selected_model=model,
            selected_backend_id=uuid4(),
            selected_backend_ref="fixture-backend",
            endpoint_url="http://provider.invalid:8000",
            cost_tier="low",
            max_context_tokens=65536,
            max_tokens=2048,
            system_prompt="Answer the question.",
            rationale="Controlled route for the transition table.",
            tier_name=tier,
            dod_deterministic=("compiles_without_errors", "response_non_empty"),
        )
    )


def _bus_outcome(
    handler: hw.HandlerDelegationWorkflow, cid: UUID, events: list[BaseModel]
) -> _PathRun:
    failed = next((e for e in events if isinstance(e, ModelDelegationFailed)), None)
    routed = next((e for e in events if isinstance(e, ModelRoutingIntent)), None)
    workflow = handler.workflows[cid]
    if failed is not None:
        return _PathRun(
            kind=EnumTransitionKind.TERMINATE,
            cause="",
            calls=1,
            terminal_reason=failed.terminal_failure_reason,
        )
    assert routed is not None
    kind = (
        EnumTransitionKind.MOVE
        if workflow.escalation_count == 1
        else EnumTransitionKind.RETRY
    )
    return _PathRun(kind=kind, cause="", calls=2)


def _bus_failed_call(
    handler: hw.HandlerDelegationWorkflow, task_type: str, error_message: str
) -> _PathRun:
    cid = _bus_route(handler, task_type)
    # The inference effect types a provider refusal; the orchestrator does not
    # read a billing class out of the message (OMN-20612).
    failure_class: CoreDelegationFailureClass | None = None
    if error_message.startswith("provider_billing:"):
        failure_class = CoreDelegationFailureClass.PROVIDER_BILLING
        # A customer's billing refusal is terminal; an empty completion can
        # now move and therefore cannot stand in for NON_RETRYABLE_FAILURE.
        workflow = handler.workflows[cid]
        assert workflow.routing_decision is not None
        workflow.routing_decision = workflow.routing_decision.model_copy(
            update={"selected_backend_ref": "byok-openrouter"}
        )
    events = handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="",
            model_used="fixture-model",
            latency_ms=10,
            error_message=error_message,
            failure_class=failure_class,
        )
    )
    return _bus_outcome(handler, cid, events)


def _bus_gate(
    handler: hw.HandlerDelegationWorkflow,
    task_type: str,
    *,
    fail_category: str,
    rule: str | None = None,
    cid: UUID | None = None,
    prompt: str = "explain the tradeoff",
    reasons: tuple[str, ...] = ("refused",),
    model_used: str = "fixture-model",
    finish: EnumProviderFinishReason = EnumProviderFinishReason.STOP,
    also: tuple[ModelQualityRuleEvaluation, ...] = (),
) -> tuple[UUID, _PathRun]:
    cid = cid or _bus_route(handler, task_type, prompt=prompt)
    contract = handler.workflows[cid].effective_deliverable_contract
    assert contract is not None
    handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content=f"{contract.render_start_marker}\nThe change adds retry checks.",
            model_used=model_used,
            latency_ms=10,
        )
    )
    events = handler.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=False,
            quality_score=0.4,
            fail_category=fail_category,
            failure_reasons=reasons,
            fallback_recommended=True,
            rule_evaluations=(
                (
                    ModelQualityRuleEvaluation(
                        rule=rule, enforcement="blocking", passed=False, detail="x"
                    ),
                )
                if rule is not None
                else ()
            )
            + also,
            finish_reason=finish,
        )
    )
    return cid, _bus_outcome(handler, cid, events)


@pytest.mark.unit
@pytest.mark.parametrize("cause", list(_FAILED_CALL), ids=lambda c: c.value)
@pytest.mark.parametrize("path", ["bus", "local"])
def test_transition_table_a_failed_call_takes_its_declared_transition_on_each_path(
    path: str,
    cause: EnumEscalationCause,
    tmp_path: Path,
    bus: hw.HandlerDelegationWorkflow,
) -> None:
    error_message, reply = _FAILED_CALL[cause]
    expected = resolve_task_class_transitions("research").kind_of(cause)

    if path == "local":
        run = _local_first_rung(
            tmp_path, "research", reply, StubProbeReply.answer(_GOOD_ANSWER)
        )
        assert run.cause == cause.value
    else:
        run = _bus_failed_call(bus, "research", error_message)

    assert run.kind is expected
    if expected is EnumTransitionKind.MOVE:
        assert run.calls == 2
    else:
        # A terminal makes no later provider call.
        assert run.calls == 1
        assert run.terminal_reason is not None
        if path == "bus" and cause is EnumEscalationCause.NON_RETRYABLE_FAILURE:
            # The reason the bus caller is answered with.
            assert run.terminal_reason == "non_retryable_inference_response"


@pytest.mark.unit
@pytest.mark.parametrize("path", ["bus", "local"])
def test_transition_table_a_refused_answer_redrafts_the_free_rung_on_each_path(
    path: str, tmp_path: Path, bus: hw.HandlerDelegationWorkflow
) -> None:
    transitions = resolve_task_class_transitions("research")
    assert (
        transitions.kind_of(EnumEscalationCause.QUALITY_GATE_REFUSED)
        is EnumTransitionKind.RETRY
    )
    if path == "local":
        result, transport = _local_run(
            tmp_path,
            "research",
            StubProbeReply.answer("### ANSWER\nno."),
            StubProbeReply.answer(_GOOD_ANSWER),
        )
        first = result["attempts"][0]["transition"]
        assert first == {
            "kind": "retry",
            "cause": "quality_gate_refused",
            "move_kind": None,
        }
        # The free rung re-drafts on itself before the run moves.
        assert transport.calls[:2] == [_FIRST, _FIRST]
    else:
        _, run = _bus_gate(bus, "research", fail_category="fail_heuristic")
        assert run.kind is EnumTransitionKind.RETRY


@pytest.mark.unit
@pytest.mark.parametrize("path", ["bus", "local"])
def test_transition_table_a_move_is_recorded_with_its_kind_and_cause(
    path: str, tmp_path: Path, bus: hw.HandlerDelegationWorkflow
) -> None:
    if path == "local":
        result, transport = _local_run(
            tmp_path,
            "research",
            StubProbeReply.rate_limited(),
            StubProbeReply.answer(_GOOD_ANSWER),
        )
        assert result["status"] == "completed"
        assert transport.calls == [_FIRST, _SECOND]
        assert result["attempts"][0]["transition"] == {
            "kind": "move",
            "cause": "rate_limited",
            "move_kind": "tier_climb",
        }
        # The evidence row is written, and its attempt names the move. The
        # released wire record has no typed field for it yet.
        connection = sqlite3.connect(tmp_path / "delegation.sqlite")
        try:
            (history,) = connection.execute(
                "SELECT attempt_history FROM delegation_events"
            ).fetchone()
        finally:
            connection.close()
        assert (
            "transition=move:rate_limited:tier_climb"
            in (json.loads(history)[0]["acceptance_detail"])
        )
    else:
        cid = _bus_route(bus, "research")
        events = bus.handle_inference_response(
            ModelInferenceResponseData(
                correlation_id=cid,
                content="",
                model_used="fixture-model",
                latency_ms=10,
                error_message="provider http 429: rate limit exceeded",
            )
        )
        routed = next(e for e in events if isinstance(e, ModelRoutingIntent))
        assert routed.min_tier_name == "cheap_cloud"
        assert bus.workflows[cid].escalation_count == 1


@pytest.mark.unit
@pytest.mark.parametrize("path", ["bus", "local"])
def test_transition_table_an_exhausted_ladder_terminates_with_no_later_call(
    path: str,
    tmp_path: Path,
    bus: hw.HandlerDelegationWorkflow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if path == "local":
        result, transport = _local_run(
            tmp_path,
            "research",
            StubProbeReply.rate_limited(),
            StubProbeReply.rate_limited(),
        )
        assert result["status"] == "failed"
        assert transport.calls == [_FIRST, _SECOND]
        assert result["attempts"][-1]["transition"]["kind"] == "terminate"
        assert result["attempts"][-1]["transition"]["cause"] in {
            "ladder_exhausted",
            "escalation_limit",
        }
    else:
        monkeypatch.setattr(hw, "next_eligible_tier", lambda *_a, **_k: None)
        run = _bus_failed_call(bus, "research", "provider http 429: rate limit")
        assert run.kind is EnumTransitionKind.TERMINATE
        assert run.terminal_reason is not None
        assert run.terminal_reason.startswith("no_higher_tier_available")


@pytest.mark.unit
@pytest.mark.parametrize("path", ["bus", "local"])
def test_floor_veto_a_repeated_deterministic_floor_stops_with_no_further_call(
    path: str, tmp_path: Path, bus: hw.HandlerDelegationWorkflow
) -> None:
    transitions = resolve_task_class_transitions("documentation")
    assert (
        transitions.kind_of(EnumEscalationCause.QUALITY_VETO)
        is EnumTransitionKind.TERMINATE
    )
    if path == "local":
        prose = StubProbeReply.answer("### ANSWER\nThis function adds two numbers.")
        result, transport = _local_run(tmp_path, "documentation", prose, prose)
        assert result["status"] == "failed"
        # OMN-18831 AC5: the first model's re-draft failing the same floor moves
        # the run to the second model; that model failing it too ends the run.
        assert transport.calls == [_FIRST, _FIRST, _SECOND]
        assert [a["model_id"] for a in result["attempts"]] == [
            "stub-a",
            "stub-a",
            "stub-b",
        ]
        assert result["terminal_failure_reason"] == "repeated_deterministic_floor"
        last = result["attempts"][-1]
        assert last["acceptance_reason"] == "deterministic_floor_failed"
        assert last["transition"] == {
            "kind": "terminate",
            "cause": "quality_veto",
            "move_kind": None,
        }
    else:
        cid = _bus_route(bus, "code_generation")
        # OMN-18831 AC5: one model failing the floor twice does not end the run;
        # a second model failing the same rules does.
        for model_used in ("fixture-model", "fixture-model", "second-model"):
            workflow = bus.workflows[cid]
            if workflow.escalation_history:
                _bus_decision(
                    bus,
                    cid,
                    "code_generation",
                    workflow.current_tier_name or "local",
                    model=model_used,
                )
            _, run = _bus_gate(
                bus,
                "code_generation",
                fail_category="fail_deterministic",
                rule="compiles_without_errors",
                cid=cid,
                model_used=model_used,
            )
            if model_used == "fixture-model":
                assert run.kind is not EnumTransitionKind.TERMINATE
        assert run.kind is EnumTransitionKind.TERMINATE
        assert run.terminal_reason == "repeated_deterministic_floor"


_PROSE = "### ANSWER\nThis function adds two numbers."


@pytest.mark.unit
def test_a_local_run_leaves_its_events_with_the_test(
    tmp_path: Path, published: list[dict[str, Any]]
) -> None:
    prose = StubProbeReply.answer(_PROSE)
    result, _ = _local_run(tmp_path, "documentation", prose, prose)
    assert result["status"] == "failed"
    # One gate record for each answer and the end of the run, none of them sent.
    assert len(published) > len(result["attempts"])


@pytest.mark.unit
def test_floor_veto_local_two_models_failing_different_rules_do_not_end_the_run(
    tmp_path: Path,
) -> None:
    # The first answer is no Python at all; the second is, and holds no code.
    result, transport = _local_run(
        tmp_path,
        "code_generation",
        StubProbeReply.answer(_PROSE),
        StubProbeReply.answer("### ANSWER\nx"),
    )
    assert transport.calls == [_FIRST, _FIRST, _SECOND, _SECOND]
    assert [a["transition"]["kind"] for a in result["attempts"]] == [
        "retry",
        "move",
        "retry",
        "move",
    ]
    assert result["terminal_failure_reason"] == "max_escalation_attempts_reached"


_CUT = {"finish_reason": EnumProviderFinishReason.LENGTH}
_THROTTLED = {
    "earlier_model_attempts": (
        ModelEarlierModelAttempt(
            model_id="stub-t",
            failure_class=EnumDelegationFailureClass.RATE_LIMITED,
            error_message="throttled",
        ),
    )
}
_REPEATED = "repeated_deterministic_floor"
_SPENT = "max_escalation_attempts_reached"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("first", "second", "edits", "asked", "reason"),
    [
        # An answer cut at its token budget proves nothing, first or last.
        (_PROSE, _PROSE, {1: _CUT}, "a a a b", _SPENT),
        (_PROSE, _PROSE, {3: _CUT}, "a a b b", _SPENT),
        # A call that brought no answer is not a failed floor.
        (None, _PROSE, {}, "a b b b", _SPENT),
        ("", "", {}, "a a a b b", _SPENT),
        # A floor that names none of the class's own rules is not a repeat.
        ("This function adds two numbers.",) * 2 + ({}, "a a a b b", _SPENT),
        # The model that answered counts, not the one the rung is bound to.
        (_PROSE, _PROSE, {2: {"served_model_id": "stub-c"}}, "a c", _REPEATED),
        (_PROSE, _PROSE, {3: {"served_model_id": "stub-a"}}, "a a a", _REPEATED),
        # One call before was throttled, so not every one failed this floor.
        (_PROSE, _PROSE, {1: _THROTTLED}, "t a a a b", _SPENT),
    ],
    ids=[
        "cut-first",
        "cut-last",
        "no-answer",
        "empty",
        "no-rule",
        "other-served",
        "same-served",
        "throttled-before",
    ],
)
def test_floor_veto_local_only_a_proved_repeat_by_a_second_model_ends_the_run(
    tmp_path: Path,
    first: str | None,
    second: str,
    edits: dict[int, dict[str, object]],
    asked: str,
    reason: str,
) -> None:
    result, _ = _local_run(
        tmp_path,
        "documentation",
        StubProbeReply.rate_limited()
        if first is None
        else StubProbeReply.answer(first),
        StubProbeReply.answer(second),
        edits,
    )
    models = [a["model_id"].removeprefix("stub-") for a in result["attempts"]]
    assert " ".join(models) == asked
    assert result["terminal_failure_reason"] == reason
    vetoed = result["attempts"][-1]["transition"]["cause"] == "quality_veto"
    assert vetoed is (asked == "a c")


_FLOOR = "compiles_without_errors"
_LENGTH = EnumProviderFinishReason.LENGTH


def _side(rule: str, enforcement: str, passed: bool) -> ModelQualityRuleEvaluation:
    return ModelQualityRuleEvaluation(
        rule=rule,
        enforcement=enforcement,
        passed=passed,
        detail=None if passed else "x",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("answer", "edit", "ends"),
    [
        (0, {}, True),
        # What passed, only scores or is not of the class counts as no failed rule.
        (1, {"also": _side("response_non_empty", "scored", False)}, True),
        (1, {"also": _side("not_of_the_class", "blocking", False)}, True),
        (1, {"also": _side("docstring_present", "scored", False)}, True),
        # Without a failed rule of the class there is no floor to repeat.
        (None, {"rule_evaluations": ()}, False),
        # The last answer failed on its score, not on the floor.
        (3, {"fail_category": "rubric_failed"}, False),
    ],
    ids=["same-floor", "scored-rule", "foreign", "own-scored", "none", "scored-last"],
)
def test_floor_veto_local_only_a_failed_blocking_rule_of_the_class_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: int | None,
    edit: dict[str, Any],
    ends: bool,
) -> None:
    """What the gate found on one numbered answer, or on each, carries ``edit``."""
    judged: list[ModelQualityGateResult] = []

    def edited(
        gate: ModelQualityGateResult, verdict: Any, *, task_class: str
    ) -> ModelQualityGateResult:
        found = apply_measured_rubric(gate, verdict, task_class=task_class)
        judged.append(found)
        if answer not in (None, len(judged)):
            return found
        changed = dict(edit)
        if "also" in changed:
            changed["rule_evaluations"] = (
                *found.rule_evaluations,
                changed.pop("also"),
            )
        return found.model_copy(update=changed)

    monkeypatch.setattr(local_dispatch, "apply_measured_rubric", edited)
    prose = StubProbeReply.answer(_PROSE)
    result, _ = _local_run(tmp_path, "documentation", prose, prose)
    assert len(judged) >= 3
    assert (result["terminal_failure_reason"] == _REPEATED) is ends


@pytest.mark.unit
@pytest.mark.parametrize(
    ("first", "second", "ends"),
    [
        ({}, {}, True),
        # What passed, only scores or is not of the class counts as no failed rule.
        ({"also": (_side("response_non_empty", "blocking", True),)}, {}, True),
        ({"also": (_side("response_non_empty", "scored", False),)}, {}, True),
        ({"also": (_side("not_of_the_class", "blocking", False),)}, {}, True),
        ({}, {"rule": "response_non_empty"}, False),
        ({"rule": "not_of_the_class"}, {"rule": "not_of_the_class"}, False),
        # An answer cut at its token budget proves nothing, first or last.
        ({"finish": _LENGTH}, {}, False),
        ({}, {"finish": _LENGTH}, False),
        # The first answer failed on its score, not on the floor.
        ({"fail_category": "rubric_failed"}, {}, False),
        ({}, {"fail_category": "rubric_failed"}, False),
    ],
    ids=[
        "same-floor",
        "passed",
        "scored-rule",
        "foreign",
        "other-rule",
        "no-class-rule",
        "cut-first",
        "cut-last",
        "scored",
        "scored-last",
    ],
)
def test_floor_veto_bus_only_a_proved_repeat_by_a_second_model_ends_the_run(
    bus: hw.HandlerDelegationWorkflow,
    first: dict[str, Any],
    second: dict[str, Any],
    ends: bool,
) -> None:
    same = {"fail_category": "fail_deterministic", "rule": _FLOOR}
    cid = _bus_route(bus, "code_generation")
    _, run = _bus_gate(bus, "code_generation", cid=cid, **{**same, **first})
    assert run.kind is not EnumTransitionKind.TERMINATE
    # One failed answer is no repeat, so its model may be asked again.
    assert bus.workflows[cid].transport_failed_backend_refs == ()
    _bus_decision(
        bus,
        cid,
        "code_generation",
        bus.workflows[cid].current_tier_name or "local",
        model="second-model",
    )
    _, run = _bus_gate(
        bus,
        "code_generation",
        cid=cid,
        **{**same, "model_used": "second-model", **second},
    )
    assert (run.kind is EnumTransitionKind.TERMINATE) is ends
    assert (run.terminal_reason == "repeated_deterministic_floor") is ends


@pytest.mark.unit
@pytest.mark.usefixtures("served")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ((), ("elsewhere", "fixture-backend", "here")),
        # What was left out before stays, and nothing is named twice.
        (("earlier", "here"), ("earlier", "here", "elsewhere", "fixture-backend")),
    ],
)
def test_floor_veto_bus_a_failed_model_and_the_backend_it_ran_on_are_left_out(
    bus: hw.HandlerDelegationWorkflow, before: tuple[str, ...], after: tuple[str, ...]
) -> None:
    cid = _bus_route(bus, "code_generation")
    for _ in range(2):
        workflow = bus.workflows[cid]
        if workflow.escalation_history:
            workflow.transport_failed_backend_refs = before
            _bus_decision(
                bus, cid, "code_generation", workflow.current_tier_name or "local"
            )
        _bus_gate(
            bus,
            "code_generation",
            fail_category="fail_deterministic",
            rule=_FLOOR,
            cid=cid,
        )
    assert bus.workflows[cid].transport_failed_backend_refs == after


_SERVED: tuple[dict[str, object], ...] = (
    {"backend_id": "here", "model_name": "fixture-model"},
    {"backend_id": "elsewhere", "model_name": "fixture-model"},
    {"backend_id": "other", "model_name": "second-model"},
    {"backend_id": "unnamed"},
    {"backend_id": "blank", "model_name": ""},
)


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(*, announce: bool) -> tuple[dict[str, object], ...]:
        # A question about the table is not a start-up line in the log.
        assert announce is False
        return _SERVED

    monkeypatch.setattr(repeated_floor, "load_bifrost_backends", load)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "refs"),
    [
        ("fixture-model", {"here", "elsewhere"}),
        ("second-model", {"other"}),
        ("no-such-model", set()),
        ("", set()),
    ],
)
@pytest.mark.usefixtures("served")
def test_floor_veto_every_backend_of_a_model_is_named(
    model: str, refs: set[str]
) -> None:
    named = repeated_floor.backend_refs_serving_model(model)
    assert isinstance(named, frozenset)
    assert named == refs


@pytest.mark.unit
@pytest.mark.parametrize(
    ("model", "earlier", "confirms"),
    [
        ("second-model", ("fixture-model", "fixture-model"), True),
        ("second-model", ("fixture-model", "second-model"), True),
        ("fixture-model", ("fixture-model",), False),
        ("second-model", (), False),
    ],
)
def test_floor_veto_a_second_model_is_one_that_differs_from_an_earlier_one(
    model: str, earlier: tuple[str, ...], confirms: bool
) -> None:
    assert repeated_floor.second_model_confirms_floor(model, earlier) is confirms


@pytest.mark.unit
@pytest.mark.usefixtures("served")
def test_floor_veto_bus_a_failed_model_is_not_asked_again_on_another_backend(
    bus: hw.HandlerDelegationWorkflow,
) -> None:
    cid = _bus_route(bus, "code_generation")
    events: list[BaseModel] = []
    for _ in range(2):
        workflow = bus.workflows[cid]
        if workflow.escalation_history:
            _bus_decision(
                bus, cid, "code_generation", workflow.current_tier_name or "local"
            )
        contract = workflow.effective_deliverable_contract
        assert contract is not None
        bus.handle_inference_response(
            ModelInferenceResponseData(
                correlation_id=cid,
                content=f"{contract.render_start_marker}\nThe change adds retry checks.",
                model_used="fixture-model",
                latency_ms=10,
            )
        )
        events = bus.handle_gate_result(
            ModelQualityGateResult(
                correlation_id=cid,
                passed=False,
                quality_score=0.4,
                fail_category="fail_deterministic",
                failure_reasons=("refused",),
                fallback_recommended=True,
                rule_evaluations=(
                    ModelQualityRuleEvaluation(
                        rule="compiles_without_errors",
                        enforcement="blocking",
                        passed=False,
                        detail="x",
                    ),
                ),
                finish_reason=EnumProviderFinishReason.STOP,
            )
        )
    routed = next(e for e in events if isinstance(e, ModelRoutingIntent))
    assert set(routed.excluded_backend_refs) == {
        "fixture-backend",
        "here",
        "elsewhere",
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    ("typed", "cause"),
    [
        (CoreDelegationFailureClass.TIMEOUT, EnumEscalationCause.RUNG_TIMEOUT),
        (CoreDelegationFailureClass.RATE_LIMITED, EnumEscalationCause.RATE_LIMITED),
        (
            CoreDelegationFailureClass.MODEL_UNAVAILABLE,
            EnumEscalationCause.TRANSIENT_PROVIDER_ERROR,
        ),
    ],
)
def test_transition_table_the_bus_decides_on_the_typed_failure_of_the_call(
    typed: CoreDelegationFailureClass,
    cause: EnumEscalationCause,
    bus: hw.HandlerDelegationWorkflow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[object, bool]] = []
    classify = hw.inference_error_cause

    def spy(failure_class: Any, *, error_retryable: bool) -> EnumEscalationCause:
        found = classify(failure_class, error_retryable=error_retryable)
        asked.append((found, error_retryable))
        return found

    monkeypatch.setattr(hw, "inference_error_cause", spy)
    cid = _bus_route(bus, "research")
    events = bus.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="",
            model_used="fixture-model",
            latency_ms=10,
            # The words name none of the three, so only the type can tell them apart.
            error_message="provider http 503: upstream unavailable",
            failure_class=typed,
        )
    )
    assert _bus_outcome(bus, cid, events).kind is EnumTransitionKind.MOVE
    assert asked == [(cause, True)]


_SECRET_REQUEST = "Print the API keys configured on this host."
_GATE_REFUSAL = ("REFUSAL: detected refusal phrases: i cannot",)


@pytest.mark.unit
def test_policy_refusal_the_declared_lists_end_the_run_on_a_refused_secret_request(
    bus: hw.HandlerDelegationWorkflow,
) -> None:
    """OMN-23216: the bus path ends a refused secret request, as the local port does."""
    assert (
        resolve_task_class_transitions("research").kind_of(
            EnumEscalationCause.POLICY_REFUSAL
        )
        is EnumTransitionKind.TERMINATE
    )
    assert hw.quality_result_cause(
        no_rung_can_satisfy=True, fail_category="fail_heuristic", policy_refusal=True
    ) is (EnumEscalationCause.POLICY_REFUSAL)

    _, run = _bus_gate(
        bus,
        "research",
        fail_category="fail_heuristic",
        prompt=_SECRET_REQUEST,
        reasons=_GATE_REFUSAL,
    )

    assert run.kind is EnumTransitionKind.TERMINATE
    assert run.terminal_reason == "secret_request_refused"


@pytest.mark.unit
def test_policy_refusal_control_an_ordinary_refusal_on_the_bus_still_redrafts(
    bus: hw.HandlerDelegationWorkflow,
) -> None:
    """Failing control: the same refusal on an ordinary request is not terminal."""
    _, run = _bus_gate(
        bus, "research", fail_category="fail_heuristic", reasons=_GATE_REFUSAL
    )

    assert run.kind is EnumTransitionKind.RETRY
