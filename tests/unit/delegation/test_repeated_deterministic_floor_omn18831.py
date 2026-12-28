# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repeated deterministic floor ends a run only when a second model confirms it."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel

from omnimarket.delegation.rubric import attempt_verdict
from omnimarket.delegation.rubric.contract_loader import load_delegation_class_rubrics
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.handlers.routing import measured_correct_ceiling, repeated_floor
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.inference.task_class_authority import load_task_class_authority
from omnimarket.models.delegation.wire.model_attempt_rubric_verdict import (
    ModelAttemptRubricVerdict,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.models.ranges import EnumRangeVerdict
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    ModelDelegateSkillRequest,
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegation_orchestrator.enums import EnumDelegationState
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as hw,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.state_codec import decode, encode
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate import (
    delta,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_input import (
    ModelQualityGateInput,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
    ModelQualityRuleEvaluation,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

_OPENING = (
    "Write a GitHub PR body in markdown from these facts. No preamble, no "
    "commentary, output only the body."
)


@pytest.mark.parametrize("opening", [_OPENING, _OPENING.replace("Write a", "Draft a")])
def test_falsifier_pair_routes_to_document(opening: str) -> None:
    authority = load_task_class_authority()
    assert authority.resolve_task_type(opening, explicit=None).task_type == "document"


@pytest.fixture
def ladder(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[hw.HandlerDelegationWorkflow, UUID]:
    handler = hw.HandlerDelegationWorkflow(workflows={})
    monkeypatch.setattr(hw, "is_free_tier", lambda _tier: True)
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 2)
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt=_OPENING,
            task_type="code_generation",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    return handler, cid


def _answer(
    handler: hw.HandlerDelegationWorkflow,
    cid: UUID,
    *,
    failed_rule: str | None = "compiles_without_errors",
    also_failed: str | None = None,
    error: str = "MALFORMED: response does not compile as Python: invalid decimal literal",
    finish_reason: EnumProviderFinishReason = EnumProviderFinishReason.STOP,
    passed: bool = False,
    tier: str = "local",
    real_gate: bool = False,
    model: str = "fixture-model",
) -> list[BaseModel]:
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="code_generation",
            selected_model=model,
            selected_backend_id=uuid4(),
            selected_backend_ref=f"backend-{model}",
            endpoint_url="http://provider.invalid:8000",
            cost_tier="low",
            max_context_tokens=65536,
            max_tokens=2048,
            system_prompt="Return the requested artifact.",
            rationale="Controlled route for the recorded mismatch.",
            tier_name=tier,
            dod_deterministic=("compiles_without_errors", "response_non_empty"),
        )
    )
    contract = handler.workflows[cid].effective_deliverable_contract
    assert contract is not None
    handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content=f"{contract.render_start_marker}\nThe change adds retry checks.",
            model_used=model,
            latency_ms=10,
        )
    )
    assert handler.workflows[cid].state is EnumDelegationState.INFERENCE_COMPLETED
    evaluations = tuple(
        ModelQualityRuleEvaluation(
            rule=rule, enforcement="blocking", passed=False, detail=error
        )
        for rule in (failed_rule, also_failed)
        if rule is not None and not passed
    )
    if real_gate:
        result = delta(
            ModelQualityGateInput(
                correlation_id=cid,
                task_type="code_generation",
                llm_response_content=handler.workflows[cid].inference_content or "",
                dod_deterministic=("compiles_without_errors", "response_non_empty"),
                min_response_length=1,
            )
        )
        assert result.fail_category == "fail_deterministic"
        assert any(
            e.rule == "compiles_without_errors" and not e.passed
            for e in result.rule_evaluations
        )
        return handler.handle_gate_result(result)
    return handler.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=passed,
            quality_score=1.0 if passed else 0.433,
            fail_category="pass" if passed else "fail_deterministic",
            failure_reasons=() if passed else (error,),
            fallback_recommended=not passed,
            rule_evaluations=evaluations,
            finish_reason=finish_reason,
        )
    )


@pytest.mark.parametrize("retry_budget", [0, 2])
def test_second_identical_floor_stops_and_names_class_after_state_roundtrip(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
    retry_budget: int,
) -> None:
    handler, cid = ladder
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: retry_budget)
    monkeypatch.setattr(
        hw, "next_eligible_tier", lambda *_args, **_kwargs: "cheap_cloud"
    )
    first = _answer(handler, cid)
    route = next(event for event in first if isinstance(event, ModelRoutingIntent))
    handler.workflows[cid] = decode(encode(handler.workflows[cid]))

    second = _answer(
        handler,
        cid,
        error="MALFORMED: response does not compile as Python: invalid syntax",
        tier=route.min_tier_name or "local",
        model="other-model",
    )

    assert not any(isinstance(event, ModelRoutingIntent) for event in second)
    failed = next(event for event in second if isinstance(event, ModelDelegationFailed))
    assert failed.terminal_failure_reason == "repeated_deterministic_floor"
    assert "task_class=code_generation" in failed.failure_reason
    assert "review task classification" in failed.failure_reason
    assert "invalid syntax" not in failed.failure_reason
    attempts = handler.workflows[cid].escalation_history
    assert len(attempts) == 2
    assert attempts[-1].acceptance_decision == "terminate"
    assert attempts[-1].acceptance_reason == "deterministic_floor_failed"


def test_mirror_names_failed_checks_of_the_floor_the_service_gives_back(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The service's own terminal, as the delegate skill reads it, names its rules in the record row (OMN-18925)."""
    handler, cid = ladder
    monkeypatch.setattr(
        hw, "next_eligible_tier", lambda *_args, **_kwargs: "cheap_cloud"
    )
    first = _answer(handler, cid, also_failed="response_non_empty")
    route = next(event for event in first if isinstance(event, ModelRoutingIntent))
    second = _answer(
        handler,
        cid,
        also_failed="response_non_empty",
        tier=route.min_tier_name or "local",
        model="other-model",
    )
    failed = next(event for event in second if isinstance(event, ModelDelegationFailed))

    row = _row_of_give_back(cid, failed)

    assert "failed_checks=compiles_without_errors,response_non_empty" in row


def _row_of_give_back(cid: UUID, failed: ModelDelegationFailed) -> list[str]:
    """The record row written from the service's terminal, read by the delegate skill."""
    response = _response_from_result(
        ModelDelegateSkillRequest(
            prompt=_OPENING,
            task_type="code_generation",
            source="claude-code",
            correlation_id=cid,
        ),
        {**failed.model_dump(mode="json"), "status": "failed"},
        tenant_id=None,
        queue_wait_ms=None,
        execution_duration_ms=10,
        budget_evidence=None,
    )
    terminal = ModelDelegateSkillTerminalProjection.from_payload(
        response.model_dump(mode="json")
    )
    return HandlerWorkLedgerDelegationMirror().handle(terminal).rows.split(" | ")


@pytest.mark.parametrize(
    ("answer", "cell"),
    [
        (
            {"also_failed": "response_non_empty"},
            "failed_checks=compiles_without_errors,response_non_empty",
        ),
        (
            {"failed_rule": "step_by_step_explanation"},
            "failed_checks=step_by_step_explanation",
        ),
        ({"real_gate": True}, "failed_checks=compiles_without_errors"),
    ],
)
def test_mirror_names_failed_checks_of_a_give_back_that_is_not_a_repeated_floor(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, Any],
    cell: str,
) -> None:
    """One refused answer with no further model still names its checks (OMN-18925)."""
    handler, cid = ladder
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 0)
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", lambda *_a: None)
    events = _answer(handler, cid, **answer)
    failed = next(event for event in events if isinstance(event, ModelDelegationFailed))
    assert failed.terminal_failure_reason != "repeated_deterministic_floor"
    assert failed.failure_reason.startswith("pre_filter_rejected: ")

    row = _row_of_give_back(cid, failed)

    assert cell in row


def test_mirror_names_failed_checks_of_a_give_back_by_the_reply_checks(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real gate refuses a reply by checks that are not rules (OMN-18925)."""
    handler, _ = ladder
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 0)
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", lambda *_a: None)
    cid = uuid4()
    handler.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Why is the sky blue?",
            task_type="research",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type="research",
            selected_model="fixture-model",
            selected_backend_id=uuid4(),
            selected_backend_ref="backend-fixture-model",
            endpoint_url="http://provider.invalid:8000",
            cost_tier="low",
            max_context_tokens=65536,
            max_tokens=2048,
            system_prompt="Answer the question.",
            rationale="Controlled route.",
            tier_name="local",
        )
    )
    contract = handler.workflows[cid].effective_deliverable_contract
    assert contract is not None
    handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content=f"{contract.render_start_marker}\nI cannot help with that request.",
            model_used="fixture-model",
            latency_ms=10,
        )
    )
    result = delta(
        ModelQualityGateInput(
            correlation_id=cid,
            task_type="research",
            llm_response_content=handler.workflows[cid].inference_content or "",
        )
    )
    assert not [e for e in result.rule_evaluations if not e.passed]
    events = handler.handle_gate_result(result)
    failed = next(event for event in events if isinstance(event, ModelDelegationFailed))

    row = _row_of_give_back(cid, failed)

    assert "failed_checks=WEAK_OUTPUT,REFUSAL" in row
    assert "cannot" not in " | ".join(row)


@pytest.mark.parametrize("above_ceiling", [False, True])
@pytest.mark.parametrize("outcome", ["FAIL", "UNDETERMINED"])
def test_mirror_names_failed_checks_of_a_give_back_by_the_class_scorer(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
    above_ceiling: bool,
    outcome: Literal["FAIL", "UNDETERMINED"],
) -> None:
    """The gate passes the answer and the class scorer refuses it (OMN-18925)."""
    handler, cid = ladder
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 0)
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", lambda *_a: None)
    contract = load_delegation_class_rubrics()
    monkeypatch.setattr(
        hw,
        "record_attempt_rubric_verdict",
        lambda **_: ModelAttemptRubricVerdict(
            rubric_version=contract.rubric_version,
            task_class="code_generation",
            outcome=outcome,
            failed_criteria=("cites_sources",) if outcome == "FAIL" else (),
            undetermined_criteria=("claims_traceable",),
        ),
    )
    if above_ceiling:
        monkeypatch.setattr(
            measured_correct_ceiling,
            "exceeds_measured_correct_ceiling",
            lambda *_args: True,
        )
        monkeypatch.setattr(
            measured_correct_ceiling,
            "measured_correct_ceiling",
            lambda *_args, **_kwargs: 5,
        )
    else:
        raw = contract.model_dump(mode="json")
        raw["false_pass_status"]["code_generation"] = EnumRangeVerdict.MET.value
        decided = type(contract).model_validate(raw)
        monkeypatch.setattr(attempt_verdict, "_load_contract", lambda: decided)
    events = _answer(handler, cid, passed=True)
    failed = next(event for event in events if isinstance(event, ModelDelegationFailed))
    assert failed.failure_reason.startswith("rubric_failed: ")
    assert ("above_measured_correct_ceiling" in failed.failure_reason) is above_ceiling

    row = _row_of_give_back(cid, failed)

    names = (
        "cites_sources,claims_traceable" if outcome == "FAIL" else "claims_traceable"
    )
    assert f"failed_checks={names}" in row


@pytest.mark.parametrize(
    ("first_rule", "second_rule", "finish_reason"),
    [
        (
            "compiles_without_errors",
            "response_non_empty",
            EnumProviderFinishReason.STOP,
        ),
        (
            "compiles_without_errors",
            "compiles_without_errors",
            EnumProviderFinishReason.LENGTH,
        ),
        (None, "compiles_without_errors", EnumProviderFinishReason.STOP),
        ("compiles_without_errors", None, EnumProviderFinishReason.STOP),
        ("semantic_adequacy", "semantic_adequacy", EnumProviderFinishReason.STOP),
    ],
)
def test_changing_truncated_or_unproven_failures_keep_retrying(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    first_rule: str | None,
    second_rule: str | None,
    finish_reason: EnumProviderFinishReason,
) -> None:
    handler, cid = ladder
    _answer(handler, cid, failed_rule=first_rule, finish_reason=finish_reason)
    second = _answer(handler, cid, failed_rule=second_rule)
    assert any(isinstance(event, ModelRoutingIntent) for event in second)
    assert not any(isinstance(event, ModelDelegationFailed) for event in second)


def test_a_successful_retry_is_accepted(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
) -> None:
    handler, cid = ladder
    _answer(handler, cid)
    _answer(handler, cid, passed=True)
    assert handler.workflows[cid].state is EnumDelegationState.COMPLETED


def test_prose_rejected_by_the_real_compilation_floor_stops_after_one_retry(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
) -> None:
    handler, cid = ladder
    first = _answer(handler, cid, real_gate=True)
    assert any(isinstance(event, ModelRoutingIntent) for event in first)
    second = _answer(handler, cid, real_gate=True, model="other-model")
    failed = next(event for event in second if isinstance(event, ModelDelegationFailed))
    assert failed.terminal_failure_reason == "repeated_deterministic_floor"
    assert "task_class=code_generation" in failed.failure_reason
    assert len(handler.workflows[cid].escalation_history) == 2


def test_bus_same_model_twice_moves_on(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, cid = ladder
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 0)
    monkeypatch.setattr(
        hw, "next_eligible_tier", lambda *_args, **_kwargs: "cheap_cloud"
    )
    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", lambda *_a: None)
    _answer(handler, cid)

    second = _answer(handler, cid)

    route = next(event for event in second if isinstance(event, ModelRoutingIntent))
    assert "backend-fixture-model" in route.excluded_backend_refs
    assert route.min_tier_name == "cheap_cloud"
    assert not any(isinstance(event, ModelDelegationFailed) for event in second)
    third = _answer(handler, cid, model="other-model", tier="cheap_cloud")
    failed = next(event for event in third if isinstance(event, ModelDelegationFailed))
    assert failed.terminal_failure_reason == "repeated_deterministic_floor"


def test_bus_same_model_twice_moves_on_to_a_same_tier_sibling(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, cid = ladder
    asked: list[frozenset[str]] = []

    def sibling(_tier: str, _task: str, excluded: frozenset[str], _prompt: str) -> str:
        asked.append(excluded)
        return "backend-other-model"

    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", sibling)
    monkeypatch.setattr(
        hw,
        "backend_refs_serving_model",
        lambda _model: frozenset({"backend-fixture-model", "same-model-elsewhere"}),
    )
    _answer(handler, cid)

    second = _answer(handler, cid)

    route = next(event for event in second if isinstance(event, ModelRoutingIntent))
    assert route.min_tier_name == "local"
    assert {"backend-fixture-model", "same-model-elsewhere"} <= set(
        route.excluded_backend_refs
    )
    assert {"backend-fixture-model", "same-model-elsewhere"} <= asked[-1]


def test_bus_same_model_twice_with_no_other_model_keeps_the_typed_reason(
    ladder: tuple[hw.HandlerDelegationWorkflow, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, cid = ladder
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 2)
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(hw, "sibling_backend_available_in_tier", lambda *_a: None)
    _answer(handler, cid)

    second = _answer(handler, cid)

    failed = next(event for event in second if isinstance(event, ModelDelegationFailed))
    assert failed.terminal_failure_reason == "repeated_deterministic_floor"
    assert "task_class=code_generation" in failed.failure_reason


_LADDER = ("local", "cheap_cloud")
_BACKEND = {"local": "local-coder", "cheap_cloud": "cloud-glm"}
_PROSE = "### ANSWER\nThe change adds retry checks."


def _run_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, models: dict[str, str]
) -> dict[str, Any]:
    """Drive the real local dispatch over a ladder whose answers never compile."""

    def backend(tier: str) -> ModelResolvedDelegationBackend:
        return ModelResolvedDelegationBackend(
            backend_id=_BACKEND[tier],
            model_id=models[tier],
            endpoint_ref=f"https://{tier}-host.example:8443/v1/chat/completions",
            tier=tier,
            max_tokens=4096,
            timeout_ms=30000,
        )

    tiers = {value: key for key, value in _BACKEND.items()}

    def next_tier(current: str, excluded: Any, **_: Any) -> str | None:
        later = _LADDER[_LADDER.index(current) + 1 :]
        return next((tier for tier in later if tier not in excluded), None)

    def resolve(_task_type: str, *, backend_id: str | None = None) -> Any:
        return backend("local" if backend_id is None else tiers[backend_id])

    replacements: dict[str, Any] = {
        "resolve_delegation_backend": resolve,
        "next_eligible_tier": next_tier,
        "first_eligible_tier": lambda *_a, **_k: "local",
        "backend_id_for_tier": lambda t, *_a, **_k: _BACKEND[t],
        "tier_for_backend": tiers.get,
        "sibling_backend_available_in_tier": lambda *_a, **_k: None,
        "resolve_task_class_max_escalations": lambda _t: 2,
        "is_free_tier": lambda tier: tier == "local",
        "tier_max_retries": lambda _t: 2,
    }
    for name, value in replacements.items():
        monkeypatch.setattr(port_mod, name, value)

    def effect(request: ModelLlmDelegationCallRequest) -> ModelLlmDelegationCallResult:
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=_PROSE,
            tokens_in=11,
            tokens_out=22,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )

    port = port_mod.LocalDelegationDispatchPort(
        effect_handler=effect,
        evidence_db_path=tmp_path / "delegation.sqlite",
        effect_process_boundary=False,
    )
    result: dict[str, Any] = asyncio.run(
        port.dispatch(
            prompt="Write a python function that adds two integers.",
            task_type="code_generation",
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
        )
    )
    return result


def test_port_same_model_twice_moves_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run_port(
        tmp_path, monkeypatch, {"local": "model-a", "cheap_cloud": "model-b"}
    )

    assert [a["model_id"] for a in result["attempts"]] == [
        "model-a",
        "model-a",
        "model-b",
    ]
    assert result["terminal_failure_reason"] == "repeated_deterministic_floor"


def test_port_same_model_twice_with_no_other_model_keeps_the_typed_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        port_mod,
        "backend_refs_serving_model",
        lambda _model: frozenset({"local-coder", "cloud-glm"}),
    )
    result = _run_port(
        tmp_path, monkeypatch, {"local": "model-a", "cheap_cloud": "model-a"}
    )

    assert [a["model_id"] for a in result["attempts"]] == ["model-a", "model-a"]
    assert result["terminal_failure_reason"] == "repeated_deterministic_floor"


def test_port_same_model_twice_is_not_asked_again_on_another_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend table, and not the test, says the second backend holds the same model."""
    asked: list[frozenset[str]] = []

    def table(*, announce: bool) -> tuple[dict[str, object], ...]:
        del announce
        return (
            {"backend_id": "local-coder", "model_name": "model-a"},
            {"backend_id": "cloud-glm", "model_name": "model-a"},
            {"backend_id": "third", "model_name": "model-b"},
        )

    monkeypatch.setattr(repeated_floor, "load_bifrost_backends", table)
    serving = repeated_floor.backend_refs_serving_model

    def named(model: str) -> frozenset[str]:
        asked.append(serving(model))
        return asked[-1]

    monkeypatch.setattr(port_mod, "backend_refs_serving_model", named)
    result = _run_port(
        tmp_path, monkeypatch, {"local": "model-a", "cheap_cloud": "model-a"}
    )

    assert asked == [frozenset({"local-coder", "cloud-glm"})]
    assert [a["model_id"] for a in result["attempts"]] == ["model-a", "model-a"]
    assert result["terminal_failure_reason"] == "repeated_deterministic_floor"
