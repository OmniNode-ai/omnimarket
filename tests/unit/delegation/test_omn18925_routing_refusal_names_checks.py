# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925 AC42: a refused retry keeps the refused answer's checks.

The quality check refuses an answer, the run asks routing for another attempt,
and routing refuses. The failed terminal built on that leg is followed through
the runtime port's flattening, the delegate skill response and the delegation
mirror, the path that writes the work record row. A run whose waiter a restart
destroyed reaches the same response through delegation recovery.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _request_reap_context,
    _response_from_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegation_recovery import (
    HandlerDelegationRecovery,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    ModelDelegationTerminalOutcome,
    ModelStalledDelegationClaim,
    ProtocolDelegationRecoveryPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    _flatten_terminal_payload,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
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
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

_TASK = "summarization"
_ANSWER_TEXT = "SECRET-ANSWER-TEXT"


def _refused_answer(
    handler: HandlerDelegationWorkflow,
    cid: UUID,
    *,
    failure_reasons: tuple[str, ...],
) -> None:
    """Route, answer, and fail the quality check, leaving a retry pending."""
    handler.handle_routing_decision(
        ModelRoutingDecision(
            correlation_id=cid,
            task_type=_TASK,
            selected_model="small-local-model-q4",
            selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/first"),
            selected_backend_ref="local-first",
            endpoint_url="http://198.51.100.30:8110/v1/chat/completions",
            cost_tier="low",
            max_context_tokens=12000,
            max_tokens=512,
            system_prompt="You summarize.",
            rationale="Task routed via tier 'local'.",
            tier_name="local",
        )
    )
    handler.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content="### ANSWER\nok",
            model_used="small-local-model-q4",
            latency_ms=42,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        )
    )
    handler.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=False,
            quality_score=0.4,
            failure_reasons=failure_reasons,
            fallback_recommended=True,
        )
    )


def _refused_run_terminal(
    *refusals: tuple[str, ...],
) -> tuple[dict[str, object], ModelDelegationFailed]:
    """Return the request and failed terminal of a run whose retry is refused."""
    handler = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    request = {
        "prompt": "Summarize: the build passed.",
        "task_type": _TASK,
        "correlation_id": cid,
    }
    handler.handle_delegation_request(
        ModelDelegationRequest.model_validate(
            {**request, "emitted_at": datetime.now(UTC)}
        )
    )
    for failure_reasons in refusals:
        _refused_answer(handler, cid, failure_reasons=failure_reasons)
    events = handler.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=cid,
            origin_topic=TOPIC_ID_ROUTING_REQUEST,
            failure_class="ValueError",
            failure_code=None,
            failure_reason="backend_pin_refused: the backend is not eligible",
            retryable=False,
        )
    )
    (terminal,) = [e for e in events if isinstance(e, ModelDelegationFailed)]
    return request, terminal


def _cells(response: ModelDelegateSkillResponse) -> list[str]:
    """Return the work record cells the delegation mirror writes."""
    projection = ModelDelegateSkillTerminalProjection.from_payload(
        response.model_dump(mode="json")
    )
    return HandlerWorkLedgerDelegationMirror().handle(projection).rows.split(" | ")


def _row_after_routing_refusal(*refusals: tuple[str, ...]) -> list[str]:
    """Return the row cells of a run answered on the runtime port."""
    request, terminal = _refused_run_terminal(*refusals)
    result: dict[str, object] = {
        "status": "failed",
        "error_message": terminal.failure_reason,
        **_flatten_terminal_payload(terminal.model_dump(mode="json")),
    }
    response = _response_from_result(
        ModelDelegateSkillRequest.model_validate({**request, "source": "claude-code"}),
        result,
        tenant_id=None,
        queue_wait_ms=None,
        execution_duration_ms=10,
        budget_evidence=None,
    )
    return _cells(response)


def test_the_row_names_every_check_that_refused_the_answer() -> None:
    cells = _row_after_routing_refusal(
        (
            f"MALFORMED: response does not compile: {_ANSWER_TEXT}",
            "TASK_MISMATCH: code_generation response contains no code artifact",
            "TASK_MISMATCH: failed follows_codebase_conventions",
        )
    )

    assert "failed_checks=MALFORMED,TASK_MISMATCH" in cells
    assert _ANSWER_TEXT not in " | ".join(cells)


def test_answer_text_shaped_like_a_check_is_not_named() -> None:
    cells = _row_after_routing_refusal((f"WEAK_OUTPUT: quoted; {_ANSWER_TEXT}: x",))

    assert "failed_checks=WEAK_OUTPUT" in cells
    assert _ANSWER_TEXT not in " | ".join(cells)


def test_control_a_refusal_before_any_answer_names_no_check() -> None:
    cells = _row_after_routing_refusal()

    assert not any(cell.startswith("failed_checks=") for cell in cells)


def test_the_row_names_the_checks_of_the_last_refused_answer() -> None:
    cells = _row_after_routing_refusal(
        ("WEAK_OUTPUT: first answer too short",),
        ("TASK_MISMATCH: second answer is off task",),
    )

    assert "failed_checks=TASK_MISMATCH" in cells


class _OneClaim:
    """The claim store of a run whose waiter a restart destroyed."""

    def __init__(self, request: ModelDelegateSkillRequest) -> None:
        context = _request_reap_context(request)
        assert context is not None
        self._claim = ModelStalledDelegationClaim(
            delivery_id=uuid4(),
            claimed_at=datetime.now(UTC),
            context=context.model_copy(update={"runtime_instance_id": uuid4()}),
        )

    def pending_claims(
        self, *, correlation_id: UUID
    ) -> list[ModelStalledDelegationClaim]:
        return [self._claim]

    def record_terminal(
        self, *, delivery_id: UUID, terminal: dict[str, object]
    ) -> ModelDelegationTerminalOutcome:
        return ModelDelegationTerminalOutcome(won=True, held=None)


async def test_a_run_closed_by_restart_recovery_names_the_checks() -> None:
    request, terminal = _refused_run_terminal(("WEAK_OUTPUT: too short",))
    skill_request = ModelDelegateSkillRequest.model_validate(
        {**request, "source": "claude-code"}
    )
    port = cast(ProtocolDelegationRecoveryPort, _OneClaim(skill_request))

    recovered = await HandlerDelegationRecovery(port=port).handle(terminal)

    assert recovered is not None
    assert "failed_checks=WEAK_OUTPUT" in _cells(recovered)
