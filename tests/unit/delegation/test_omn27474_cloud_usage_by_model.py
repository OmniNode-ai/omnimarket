# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 r6 G5: a cloud run books its model calls into usage by model, by the local rule.

Read on dev.dash 2026-12-18: the Usage page's usage-by-model rows were empty for every cloud run, while a local run of
the same model fills them. The usage projection (node_projection_usage_by_model_day) is deployed on the cloud and
subscribes to ``onex.evt.omniintelligence.llm-call-completed.v1``, but nothing on the cloud path published it: the
local path folds its calls in process at its terminal (port_local_delegation_dispatch._project_usage, OMN-20006),
and the cloud orchestrator's terminal named only the run.

The cloud terminal now publishes one usage call per model call that reached a provider, by the local rule:

* one call per attempt, on the model that served it, with its own cost: an escalated run's spend splits per model,
  and the calls' costs sum to the run's cost;
* tokens on the deciding (final) call only, so the usage tokens equal the runs row's tokens;
* a single call keeps the run's correlation id as its key, several take ``<correlation id>:<n>``, so a replay
  dedupes;
* the run's tier on every call, and the customer-key route's backend as the call's backend;
* a cost is measured when priced, unknown when not (TI6: a 0 is measured only on a route declared free or local),
  and (AC38, operator ruling 2026-12-24) a model id ending ":free" that the catalogue declares at $0 is a
  measured $0, as the projection books its runs row (cloud dev 2026-12-24: the usage-by-model row of
  nvidia/nemotron-3.5-super-vl:free read measured cost null and one unmeasured call while its runs row stored 0.0).

Failure modes this file catches: no usage event at all (the dev.dash finding); a prior paid attempt dropped, so the
usage total is under the run's; a prior attempt counted twice when the terminal re-serves it; tokens counted on
every attempt; an unpriced call booked as measured $0; a call that never reached a provider booked as a call; the
event bound to a topic the usage projection does not read; a ":free" call the catalogue declares at $0 booked as
unknown, or a ":free" call nothing priced, or a $0 price on an id not named ":free", booked as measured.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.models.delegation.wire import (
    EnumDelegationContentVerdict,
    EnumDelegationOperationalOutcome,
)

from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.models.model_usage_call_event import ModelUsageCallEvent
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    DelegationWorkflowState,
    HandlerDelegationWorkflow,
    TerminalEmissionInputs,
    _record_inference_response,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_escalation_attempt import (
    ModelDelegationEscalationAttempt,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_projection_usage_by_model_day import (
    HandlerProjectionUsageByModelDay,
)
from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_usage_by_model_day_store import (
    AGGREGATE_TABLE,
    CALLS_TABLE,
    apply_usage_call,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.unit.delegation.test_omn27474_cloud_reported_charge_and_run_facts import (
    _BACKEND_REF,
    _CHARGE,
    _COMPLETION_TOKENS,
    _PAID_MODEL,
    _PROMPT_TOKENS,
    _inputs,
    _workflow,
)

pytestmark = pytest.mark.unit

_TENANT = "a0ea038d-8538-494c-b004-4ceaf9677fac"
_FINAL_MODEL = "example-vendor/other-model"  # no declared price, no charge: unknown
_FINAL_PROMPT = 120
_FINAL_COMPLETION = 80
_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"


def _emit(
    workflow: DelegationWorkflowState, inputs: TerminalEmissionInputs
) -> tuple[ModelDelegationResult, list[ModelUsageCallEvent]]:
    handler = HandlerDelegationWorkflow(workflows={workflow.correlation_id: workflow})
    events = handler._emit_terminal(inputs)
    terminal = next(e for e in events if isinstance(e, ModelDelegationResult))
    return terminal, [e for e in events if isinstance(e, ModelUsageCallEvent)]


def _one_call_run(charge: Decimal | None) -> tuple[Any, list[ModelUsageCallEvent]]:
    workflow = _workflow(charge=charge, emitted_ago_s=1, started_ago_s=1)
    inputs = replace(_inputs(workflow.correlation_id), tenant_id=_TENANT)
    return _emit(workflow, inputs)


def _escalated_run() -> tuple[DelegationWorkflowState, HandlerDelegationWorkflow]:
    """A paid attempt on the customer key, rejected and banked, then a final call on another model."""
    workflow = _workflow(charge=_CHARGE, emitted_ago_s=1, started_ago_s=1)
    decision = workflow.routing_decision
    assert decision is not None
    handler = HandlerDelegationWorkflow(workflows={workflow.correlation_id: workflow})
    attempt = ModelDelegationEscalationAttempt(
        tier_name=TENANT_OVERLAY_TIER_NAME,
        model_used=_PAID_MODEL,
        quality_score=0.2,
        latency_ms=10,
        fallback_recommended=True,
        attempted_at=datetime.now(UTC),
        acceptance_decision=EnumDelegationAcceptanceDecision.CLIMB,
        acceptance_reason=EnumDelegationAcceptanceReason.PROVIDER_CALL_FAILED,
        routing_decision_id=decision.selected_backend_id,
        backend_ref=_BACKEND_REF,
    )
    cost = handler._record_escalation_attempt(
        workflow,
        attempt,
        prompt_tokens=_PROMPT_TOKENS,
        completion_tokens=_COMPLETION_TOKENS,
    )
    handler._bank_attempt_spend(
        workflow,
        cost_usd=cost,
        prompt_tokens=_PROMPT_TOKENS,
        completion_tokens=_COMPLETION_TOKENS,
    )
    return workflow, handler


def _final_inputs(workflow: DelegationWorkflowState) -> TerminalEmissionInputs:
    _record_inference_response(
        workflow,
        ModelInferenceResponseData(
            correlation_id=workflow.correlation_id,
            content="a one sentence summary",
            model_used=_FINAL_MODEL,
            prompt_tokens=_FINAL_PROMPT,
            completion_tokens=_FINAL_COMPLETION,
            total_tokens=_FINAL_PROMPT + _FINAL_COMPLETION,
        ),
    )
    return replace(
        _inputs(workflow.correlation_id, model=_FINAL_MODEL),
        prompt_tokens=_FINAL_PROMPT,
        completion_tokens=_FINAL_COMPLETION,
        total_tokens=_FINAL_PROMPT + _FINAL_COMPLETION,
        tenant_id=_TENANT,
        prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
        prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
        prior_attempt_completion_tokens=workflow.cumulative_attempt_completion_tokens,
    )


def test_a_paid_cloud_call_is_one_usage_call_keyed_by_the_run() -> None:
    terminal, usage = _one_call_run(_CHARGE)
    assert len(usage) == 1
    call = usage[0]
    assert call.call_id == str(terminal.correlation_id)
    assert call.model_name == _PAID_MODEL
    assert call.tenant_id == _TENANT
    assert (call.prompt_tokens, call.completion_tokens) == (
        terminal.prompt_tokens,
        terminal.completion_tokens,
    )
    assert call.estimated_cost_usd == pytest.approx(terminal.cumulative_attempt_cost)
    assert call.estimated_cost_usd == pytest.approx(float(_CHARGE))
    assert call.usage_source is EnumUsageSource.MEASURED
    assert call.cost_tier_name == terminal.cost_tier_name == TENANT_OVERLAY_TIER_NAME
    assert call.backend == _BACKEND_REF


def test_an_unpriced_cloud_call_is_unknown_not_a_measured_zero() -> None:
    _, usage = _one_call_run(None)
    assert len(usage) == 1
    assert usage[0].estimated_cost_usd == 0.0
    assert usage[0].usage_source is EnumUsageSource.UNKNOWN


def test_an_escalated_run_splits_its_spend_per_model_and_counts_tokens_once() -> None:
    workflow, _ = _escalated_run()
    assert workflow.cumulative_attempt_cost_usd == pytest.approx(float(_CHARGE))
    terminal, usage = _emit(workflow, _final_inputs(workflow))
    cid = str(terminal.correlation_id)
    assert [u.call_id for u in usage] == [f"{cid}:1", f"{cid}:2"]
    first, final = usage
    assert first.model_name == _PAID_MODEL
    assert first.estimated_cost_usd == pytest.approx(float(_CHARGE))
    assert first.usage_source is EnumUsageSource.MEASURED
    assert first.backend == _BACKEND_REF
    assert (first.prompt_tokens, first.completion_tokens) == (0, 0)
    assert final.model_name == _FINAL_MODEL
    assert (final.prompt_tokens, final.completion_tokens) == (
        _FINAL_PROMPT,
        _FINAL_COMPLETION,
    )
    assert final.usage_source is EnumUsageSource.UNKNOWN
    assert sum(u.estimated_cost_usd for u in usage) == pytest.approx(
        terminal.cumulative_attempt_cost
    )
    assert {u.cost_tier_name for u in usage} == {terminal.cost_tier_name}


def test_a_banked_attempt_the_terminal_re_serves_is_booked_once() -> None:
    """A failed final call with no tokens re-serves the last banked attempt; that call is not counted twice."""
    workflow, handler = _escalated_run()
    empty_final = replace(
        _inputs(workflow.correlation_id, model=_FINAL_MODEL),
        completed=False,
        quality_passed=False,
        quality_score=None,
        operational_outcome=EnumDelegationOperationalOutcome.INFERENCE_FAILED,
        content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
        failure_reason="the final call failed",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        tenant_id=_TENANT,
        prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
        prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
        prior_attempt_completion_tokens=workflow.cumulative_attempt_completion_tokens,
    )
    retained = handler._retain_last_served_usage(workflow, empty_final)
    assert retained.model_used == _PAID_MODEL  # control: the attempt is re-served
    terminal, usage = _emit(workflow, retained)
    assert (
        terminal.operational_outcome
        is EnumDelegationOperationalOutcome.INFERENCE_FAILED
    )
    assert [u.model_name for u in usage] == [_PAID_MODEL]
    assert usage[0].call_id == str(terminal.correlation_id)
    assert sum(u.estimated_cost_usd for u in usage) == pytest.approx(
        terminal.cumulative_attempt_cost
    )


def test_a_call_that_reached_no_provider_is_not_a_usage_call() -> None:
    workflow = _workflow(charge=None, emitted_ago_s=1, started_ago_s=1)
    nothing_served = replace(
        _inputs(workflow.correlation_id),
        completed=False,
        quality_passed=False,
        quality_score=None,
        operational_outcome=EnumDelegationOperationalOutcome.INFERENCE_FAILED,
        content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
        failure_reason="the final call failed",
        prompt_tokens=0,
        completion_tokens=0,
        total_tokens=0,
        tenant_id=_TENANT,
    )
    terminal, usage = _emit(workflow, nothing_served)
    assert (
        terminal.operational_outcome
        is EnumDelegationOperationalOutcome.INFERENCE_FAILED
    )
    assert terminal.cumulative_attempt_cost == 0.0
    assert usage == []
    _, control = _one_call_run(None)
    assert len(control) == 1  # control: a served unpriced call is a usage call


def test_the_usage_rows_equal_the_run_and_a_replay_changes_nothing(
    tmp_path: Path,
) -> None:
    workflow, _ = _escalated_run()
    terminal, usage = _emit(workflow, _final_inputs(workflow))
    db = SqliteDatabaseAdapter(tmp_path / "usage.sqlite")
    fold = HandlerProjectionUsageByModelDay()
    for event in usage:
        wire = ModelUsageCallEvent.model_validate(event.model_dump(mode="json"))
        assert apply_usage_call(fold.handle(wire), db) is True
    rows = db.query(AGGREGATE_TABLE)
    assert {r["model_id"] for r in rows} == {_PAID_MODEL, _FINAL_MODEL}
    assert {r["tenant_id"] for r in rows} == {_TENANT}
    assert sum(Decimal(str(r["cost_usd"])) for r in rows) == pytest.approx(
        Decimal(str(terminal.cumulative_attempt_cost))
    )
    assert sum(int(r["input_tokens"]) for r in rows) == terminal.prompt_tokens
    assert sum(int(r["output_tokens"]) for r in rows) == terminal.completion_tokens
    for event in usage:
        assert apply_usage_call(fold.handle(event), db) is False
    assert len(db.query(CALLS_TABLE)) == 2


def test_the_usage_call_is_published_on_the_topic_the_usage_projection_reads() -> None:
    orchestrator = yaml.safe_load(
        (_NODES / "node_delegation_orchestrator" / "contract.yaml").read_text()
    )
    usage = yaml.safe_load(
        (_NODES / "node_projection_usage_by_model_day" / "contract.yaml").read_text()
    )
    (read_topic,) = usage["event_bus"]["subscribe_topics"]
    # The runtime resolves an emitted class to its topic by the Model-prefix-stripped class name.
    routed = {e["event_type"]: e["topic"] for e in orchestrator["published_events"]}
    assert routed[ModelUsageCallEvent.__name__.removeprefix("Model")] == read_topic
    assert read_topic in orchestrator["event_bus"]["publish_topics"]


_FREE_MODEL = "example-vendor/example-model:free"


def _declared_price_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    model: str,
    declared: tuple[Decimal, Decimal] | None,
) -> list[ModelUsageCallEvent]:
    """One customer-key call on ``model``: OpenRouter states a charge of 0 and the catalogue declares ``declared``."""
    from omnimarket.nodes.node_delegation_orchestrator.handlers import (
        handler_delegation_workflow,
    )

    def _declared(endpoint_url: str | None, model_id: str) -> object:
        return declared if model_id == model else None

    monkeypatch.setattr(
        handler_delegation_workflow, "byok_declared_price_per_1m", _declared
    )
    workflow = _workflow(charge=Decimal("0"), emitted_ago_s=1, started_ago_s=1)
    _record_inference_response(
        workflow,
        ModelInferenceResponseData(
            correlation_id=workflow.correlation_id,
            content="a one sentence summary",
            model_used=model,
            prompt_tokens=_PROMPT_TOKENS,
            completion_tokens=_COMPLETION_TOKENS,
            total_tokens=_PROMPT_TOKENS + _COMPLETION_TOKENS,
            provider_reported_cost_usd=Decimal("0"),
        ),
    )
    inputs = replace(_inputs(workflow.correlation_id, model=model), tenant_id=_TENANT)
    _, usage = _emit(workflow, inputs)
    return usage


def test_a_free_model_the_catalogue_declares_at_zero_is_a_measured_zero_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC38 F33: the usage call agrees with the runs row, which the projection stores as a measured 0."""
    usage = _declared_price_run(
        monkeypatch, model=_FREE_MODEL, declared=(Decimal("0"), Decimal("0"))
    )
    assert len(usage) == 1
    assert usage[0].estimated_cost_usd == 0.0
    assert usage[0].usage_source is EnumUsageSource.MEASURED


def test_a_free_model_nothing_prices_stays_an_unknown_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ":free" call with no declared price is stored with no cost, so its usage call stays unknown."""
    usage = _declared_price_run(monkeypatch, model=_FREE_MODEL, declared=None)
    assert len(usage) == 1
    assert usage[0].usage_source is EnumUsageSource.UNKNOWN


def test_a_zero_price_on_a_model_not_named_free_stays_an_unknown_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only an id ending ":free" makes a declared $0 a measured call; the 2026-12-18 limit holds for any other."""
    usage = _declared_price_run(
        monkeypatch,
        model="example-vendor/promo-model",
        declared=(Decimal("0"), Decimal("0")),
    )
    assert len(usage) == 1
    assert usage[0].usage_source is EnumUsageSource.UNKNOWN
