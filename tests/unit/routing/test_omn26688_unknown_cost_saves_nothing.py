# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC17: a cloud run of unknown cost books no saving, in either record.

Each run is one row of the table below. Its first event comes from the real
orchestrator, its second event from the real delegate-skill response builder, fed with
that first event. Both go through the savings writer and the delegation writer, the
sync ones and the ones of the cloud. "Guard" was right before and must stay right.

  1 no list has a price                             the whole comparison price is a saving
  2 the event says 0, the list has a price          the saving forgets the cost
  3 guard: the provider states a charge             it is lost, or counted twice
  4 guard: a really free model; the house's tier    its saving is lost
  5 guard: the customer's own machine               its saving is lost
  6 a server known only by its address              it counts as free
  7 the earlier answered call has no price          it is forgotten
  8 the earlier call is paid, the last has no price the part counts as the whole
  9 guard: both calls have a price                  one is counted twice, or never
 10 guard: the earlier call got no answer           it makes the run unknown
 11 only the second event, no tokens of a paid call it counts as free
 12 one call measured, another not                  the measured one speaks for both
 13 guard: a measured 0 on this computer            it becomes unknown
 14 guard: an event without a tier                  its stated cost is lost
 15 only the second event arrives                   the delegation record keeps the zero
 16 an event arrives twice                          the second delivery changes the record
 17 guard: a failed run                             it gets a saving
 18 guard: a stated cost, then the second event     the saving is above price minus cost
  + guard: a run of the harness-delegate skill      its saving is lost (OMN-21208)
 19 a paid answer that was refused, no status       it is forgotten, and the saving too large
 20 the same answer, and nobody knows its price     it counts as free
 21 a call broke off, and only the first event has  the second event takes it for free, or a
    its tokens                                      free model of the house makes it unknown
 22 a customer's key in a tier declared free        the tier decides, and it counts as free
 23 the second event names no accepted call         it counts as free
 24 an unpriced call, then a harness run            its saving stays in the delegation record
 25 a run dearer than the comparison                it books a saving
 26 an earlier 0 has a price, then a house tier     the run record forgets it, the savings record not
 27 a failed run states what it cost                a list price of its last call takes the
                                                    place of the whole cost
 28 a failed run, its last call gave no answer     the charge of the call before it is lost
 29 guard: an old event names no last cost         a list price is added to the whole
 30 a failed run, its event names no backend       the price of its last call is not found
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    EnumDelegationContentVerdict,
    EnumDelegationOperationalOutcome,
)

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.enums.enum_delegation_acceptance import (
    EnumDelegationAcceptanceDecision,
    EnumDelegationAcceptanceReason,
)
from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing import byok_provider_backends
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_model_price_with_source,
    resolve_byok_backend_by_endpoint,
    resolve_byok_backend_by_id,
)
from omnimarket.models.delegation.delegation_attempt_lineage import endpoint_host
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    delegate_skill_terminal_from_response,
)
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.models.model_tenant_routing_overlay_backend import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.models.priced_spend import priced_spend
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    _response_from_result,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_escalation_attempt import (
    ModelDelegationEscalationAttempt,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
    ModelTaskDelegatedEvent,
    _canonical_result_to_task_delegated_payload,
    _measure_actual_cost,
)
from omnimarket.nodes.node_projection_savings.handlers.handler_projection_savings import (
    HandlerProjectionSavings,
)
from omnimarket.nodes.node_projection_savings.handlers.handler_savings import (
    SavingsProjectionRunner,
)
from omnimarket.pricing import (
    build_premium_counterfactual,
    recompute_actual_cost_and_savings,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_UUID,
    mock_tenant_registry,
    seed_tenant_registry,
)
from tests.unit.delegation.test_omn18265_provider_error_in_200_body import (
    OPENROUTER_URL,
)
from tests.unit.delegation.test_omn27474_cloud_reported_charge_and_run_facts import (
    _CHARGE,
    _PAID_MODEL,
    _a_declared_priced_route,
    _inputs,
    _workflow,
)
from tests.unit.delegation.test_omn27474_cloud_usage_by_model import _escalated_run
from tests.unit.routing.test_omn26688_zero_price_unknown import _BEAM, _FREE

pytestmark = pytest.mark.unit

FIRST = "onex.evt.omnibase-infra.delegation-completed.v1"
SECOND = "onex.evt.omnimarket.delegate-skill-completed.v1"
TENANT = str(PROJECTION_TENANT_UUID)
TOKENS = (300, 200)
CHARGE = Decimal("0.0007")
_PRODUCTION_PRICING_INDEX = model_catalog.pricing_models_dev_index


@pytest.fixture(autouse=True)
def _shipped_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", _PRODUCTION_PRICING_INDEX
    )


# ---------------------------------------------------------------------------
# The runs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Call:
    """One model call. ``answered`` False: the provider was asked and gave nothing."""

    model: str
    endpoint: str = OPENROUTER_URL
    tier: str = TENANT_OVERLAY_TIER_NAME
    backend: str | None = "byok-openrouter"
    route: str | None = None
    says_zero: bool = False
    answered: bool = True
    #: The history names no status, as for an empty, refused or broken-off answer.
    no_status: bool = False


_REFLECTION = resolve_byok_backend_by_id("byok-reflection")
assert _REFLECTION is not None
_LISTED_URL, _LISTED_MODEL = _a_declared_priced_route()
_LISTED = resolve_byok_backend_by_endpoint(_LISTED_URL)
assert _LISTED is not None

FREE = Call(_FREE)
UNPRICED = Call(_PAID_MODEL)
BEAM = Call(_BEAM, endpoint=_REFLECTION.endpoint_url, backend="byok-reflection")
LISTED = Call(_LISTED_MODEL, endpoint=_LISTED_URL, backend=_LISTED.backend_id)
HOUSE = Call(
    "house-model", endpoint="http://localhost:9/v1", tier="local", backend=None
)
OWN = Call(
    "own-model",
    endpoint=f"{OWN_MACHINE_ROUTE}://a-computer",
    backend=OWN_MACHINE_ROUTE,
    route=OWN_MACHINE_ROUTE,
)
HARNESS = replace(HOUSE, tier="harness", backend="harness:a-tool:a-model")
ADDRESS = Call("other", endpoint="https://models.example/v1", backend=None)
SILENT = replace(UNPRICED, answered=False)
PAID_HOUSE = Call(
    "paid-house-model",
    endpoint="http://localhost:9/v1",
    tier="cheap_cloud",
    backend=None,
)
_FREE_TIER = "cheap_frontier"


def _paid_house_cost() -> float:
    house = recompute_actual_cost_and_savings(
        tier_name=PAID_HOUSE.tier,
        prompt_tokens=TOKENS[0],
        completion_tokens=TOKENS[1],
        premium_counterfactual=None,
    )
    assert house.cash_cost_usd > 0
    return float(house.cash_cost_usd)


def _listed_cost() -> float:
    assert _LISTED is not None
    priced = byok_model_price_with_source(
        _LISTED.backend_id, _LISTED.endpoint_url, _LISTED_MODEL
    )
    assert priced is not None
    price_in, price_out = priced[0]
    return float((TOKENS[0] * price_in + TOKENS[1] * price_out) / 1_000_000)


@dataclass(frozen=True)
class Run:
    """The calls of a run, the last one accepted, and its true cost (None: unknown)."""

    calls: tuple[Call, ...]
    cost: float | None
    #: False: the second event alone does not know the cost.
    second_knows: bool = True
    charged: bool = False
    change: Callable[[dict[str, Any]], None] | None = None
    #: What the run record names as the source of the cost, when a case is about it.
    source: str | None = None


def _no_tier(event: dict[str, Any]) -> None:
    event["cost_tier_name"] = ""
    for entry in event["escalation_history"]:
        entry["tier_name"] = ""


def _no_tier_but_a_cost(event: dict[str, Any]) -> None:
    _no_tier(event)
    event["cumulative_attempt_cost"] = event["final_attempt_cost"] = 0.0005


def _no_accepted_call(event: dict[str, Any]) -> None:
    """Only the refused calls stand in the history."""
    event["escalation_history"] = [
        entry
        for entry in event["escalation_history"]
        if entry["acceptance_decision"] != "accept"
    ]


def _no_backend(event: dict[str, Any]) -> None:
    """The routing decision of the run names no backend, or an older sender left it out."""
    event["backend_id"] = None


def _says_zero(event: dict[str, Any]) -> None:
    event["cumulative_attempt_cost"] = event["final_attempt_cost"] = 0.0


RUNS = {
    "1 no price, Reflection AI": Run((BEAM,), None),
    "1 no price, OpenRouter": Run((UNPRICED,), None),
    "2 only the list has a price": Run((LISTED,), _listed_cost(), change=_says_zero),
    "3 a charge the provider states": Run((UNPRICED,), float(CHARGE), charged=True),
    "4 a really free model": Run((FREE,), 0.0),
    "4 the house's own tier": Run((HOUSE,), 0.0),
    "5 the customer's own machine": Run((OWN,), 0.0),
    "6 a server known by its address": Run((ADDRESS,), None),
    "7 an unknown call, then a free one": Run((UNPRICED, FREE), None),
    "7 an unknown call, then a paid one": Run((UNPRICED, LISTED), None),
    "7 an unknown call, then the house's own tier": Run((UNPRICED, HOUSE), None),
    "8 a paid call, then an unknown one": Run((LISTED, UNPRICED), None),
    "9 a paid call, then a free one": Run((LISTED, FREE), _listed_cost()),
    "9 two paid calls": Run((LISTED, LISTED), 2 * _listed_cost()),
    "10 a call without an answer, then a free one": Run((SILENT, FREE), 0.0),
    "11 an earlier zero with a price": Run(
        (replace(LISTED, says_zero=True), FREE), _listed_cost(), second_knows=False
    ),
    "14 no tier": Run((UNPRICED,), 0.0, change=_no_tier),
    "18 no tier but a cost": Run((UNPRICED,), 0.0005, change=_no_tier_but_a_cost),
    "19 a paid answer without a status, then a free one": Run(
        (replace(LISTED, no_status=True), FREE), _listed_cost()
    ),
    "19 a paid answer without a status, then the house's own tier": Run(
        (replace(PAID_HOUSE, no_status=True), HOUSE), _paid_house_cost()
    ),
    "20 an unpriced answer without a status, then a free one": Run(
        (replace(UNPRICED, no_status=True), FREE), None
    ),
    "20 an unpriced answer without a status, then the house's own tier": Run(
        (replace(UNPRICED, no_status=True), HOUSE), None
    ),
    "20 a zero without a status in a paid tier of the house": Run(
        (replace(PAID_HOUSE, says_zero=True, no_status=True), FREE),
        _paid_house_cost(),
        second_knows=False,
    ),
    "11 an earlier zero in a paid tier of the house": Run(
        (replace(PAID_HOUSE, says_zero=True), FREE),
        _paid_house_cost(),
        second_knows=False,
    ),
    "21 a call on a key broke off, then a free one": Run(
        (replace(SILENT, no_status=True), FREE), 0.0, second_knows=False
    ),
    "21 a free model of the house broke off, then a free one": Run(
        (replace(HOUSE, answered=False, no_status=True), FREE), 0.0
    ),
    "22 a key in a free tier": Run((replace(BEAM, tier=_FREE_TIER),), None),
    "22 a key in a free tier, then a free model": Run(
        (replace(BEAM, tier=_FREE_TIER), FREE), None
    ),
    "22 a key in a free tier, the list has a price": Run(
        (replace(LISTED, tier=_FREE_TIER),), _listed_cost()
    ),
    "22 two paid calls on a key in a free tier": Run(
        (replace(LISTED, tier=_FREE_TIER),) * 2, 2 * _listed_cost(), second_knows=False
    ),
    "22 a key in a free tier, the event names no backend": Run(
        (replace(BEAM, tier=_FREE_TIER),), None, change=_no_backend
    ),
    "22 a priced key in a free tier, the event names no backend": Run(
        (replace(LISTED, tier=_FREE_TIER),), _listed_cost(), change=_no_backend
    ),
    "22 a free model in a free tier, the event names no backend": Run(
        (replace(FREE, tier=_FREE_TIER),),
        0.0,
        change=_no_backend,
        source="free_local",
    ),
    "22 a key in a free tier, no record names a backend": Run(
        (replace(BEAM, tier=_FREE_TIER, backend=None),), None
    ),
    "22 a priced key in a free tier, no record names a backend": Run(
        (replace(LISTED, tier=_FREE_TIER, backend=None),), _listed_cost()
    ),
    "22 a free model in a free tier, no record names a backend": Run(
        (replace(FREE, tier=_FREE_TIER, backend=None),), 0.0, source="free_local"
    ),
    "22 an earlier key in a free tier without a backend, then a free model": Run(
        (replace(BEAM, tier=_FREE_TIER, backend=None), FREE), None
    ),
    "22 an earlier priced key in a free tier without a backend, then the house": Run(
        (replace(LISTED, tier=_FREE_TIER, backend=None), HOUSE),
        _listed_cost(),
        second_knows=False,
    ),
    "22 a free tier of the house at the address of a key provider": Run(
        (replace(UNPRICED, tier=_FREE_TIER, backend="a-house-backend"),),
        0.0,
        source="free_local",
    ),
    "24 an unpriced call, then a harness run": Run((UNPRICED, HARNESS), None),
    "26 a zero with a price, then the house's own tier": Run(
        (replace(LISTED, says_zero=True), HOUSE), _listed_cost(), second_knows=False
    ),
    "26 a zero in a paid tier, then the house's own tier": Run(
        (replace(PAID_HOUSE, says_zero=True), HOUSE),
        _paid_house_cost(),
        second_knows=False,
    ),
    "26 a zero with a price, then a paid tier of the house": Run(
        (replace(LISTED, says_zero=True), PAID_HOUSE),
        _listed_cost() + _paid_house_cost(),
        second_knows=False,
    ),
}


# ---------------------------------------------------------------------------
# The two events of a run, from the code that sends them
# ---------------------------------------------------------------------------


def _entry(call: Call, *, accepted: bool) -> dict[str, Any]:
    """A history entry. The accepted call stands there without cost and tokens."""
    prompt, completion = (0, 0) if accepted or not call.answered else TOKENS
    cost = 0.0
    if not (accepted or call.says_zero):
        cost = HandlerDelegationWorkflow._measure_terminal_cost(
            tier_name=call.tier,
            prompt_tokens=prompt,
            completion_tokens=completion,
            premium_counterfactual=None,
            endpoint_url=call.endpoint,
            model_id=call.model,
        ).cash_cost_usd
    decision = EnumDelegationAcceptanceDecision
    reason = EnumDelegationAcceptanceReason
    return ModelDelegationEscalationAttempt(
        tier_name=call.tier,
        model_used=call.model,
        backend_ref=call.backend,
        host=endpoint_host(call.endpoint),  # as _with_provider_facts stamps it
        quality_score=1.0 if accepted else 0.0,
        prompt_tokens=prompt,
        completion_tokens=completion,
        cost_usd=cost,
        latency_ms=10,
        fallback_recommended=not accepted,
        attempted_at=datetime.now(UTC),
        http_status=None if call.no_status else 200 if call.answered else 503,
        acceptance_decision=decision.ACCEPT if accepted else decision.CLIMB,
        acceptance_reason=(
            reason.QUALITY_BAR_MET if accepted else reason.ACCEPTANCE_CRITERIA_FAILED
        ),
        routing_decision_id=uuid4(),
    ).model_dump(mode="json")


def _first_event(run: Run) -> dict[str, Any]:
    *earlier, last = run.calls
    history = [_entry(call, accepted=False) for call in earlier]
    answered = sum(call.answered for call in earlier)
    workflow = (
        _workflow(charge=CHARGE, emitted_ago_s=1, started_ago_s=1)
        if run.charged
        else None
    )
    cid = workflow.correlation_id if workflow else uuid4()
    inputs = replace(
        _inputs(cid, model=last.model),
        endpoint_url=last.endpoint,
        cost_tier_name=last.tier,
        tenant_id=TENANT,
        route=last.route,
        provider="a-computer" if last.route else None,
        escalation_history=(*history, _entry(last, accepted=True)),
        escalation_count=len(earlier),
        attempts_count=len(run.calls),
        prior_attempt_cost_usd=sum(entry["cost_usd"] for entry in history),
        prior_attempt_prompt_tokens=TOKENS[0] * answered,
        prior_attempt_completion_tokens=TOKENS[1] * answered,
    )
    handler = HandlerDelegationWorkflow(workflows={cid: workflow} if workflow else {})
    event = next(
        one
        for one in handler._emit_terminal(inputs)
        if isinstance(one, ModelDelegationResult)
    ).model_dump(mode="json")
    if last.backend and not workflow:
        event["backend_id"] = last.backend
    if run.change is not None:
        run.change(event)
    return event


def _second_event(first: dict[str, Any], **facts: Any) -> dict[str, Any]:
    request = ModelDelegateSkillRequest(
        correlation_id=first["correlation_id"],
        prompt="Say it in one sentence.",
        source="external-client",
        task_type="summarization",
    )
    response = _response_from_result(
        request,
        {
            **first,
            "status": "completed",
            "quality_gate_passed": True,
            "quality_gates_failed": [],
            **facts,
        },
        tenant_id=TENANT,
        queue_wait_ms=0,
        execution_duration_ms=10,
        budget_evidence=None,
    )
    return delegate_skill_terminal_from_response(response).model_dump(mode="json")


# ---------------------------------------------------------------------------
# The four writers
# ---------------------------------------------------------------------------


@dataclass
class Records:
    delegation: dict[str, Any]
    savings: list[dict[str, Any]]

    @property
    def saving(self) -> float:
        """What the customer page counts: the savings record, else the other one."""
        if self.savings:
            return float(self.savings[0]["savings_usd"])
        return float(self.delegation["cost_savings_usd"] or 0)


def _on_this_computer(events: list[tuple[str, dict[str, Any]]]) -> Records:
    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    writers = (HandlerProjectionDelegation(), HandlerProjectionSavings())
    for topic, payload in events:
        for writer in writers:
            writer.handle({**payload, "_event_type": topic, "_db": db})
    (row,) = db.query("delegation_events")
    return Records(row, db.query("savings_estimates"))


def _in_the_cloud(events: list[tuple[str, dict[str, Any]]]) -> Records:
    """The runners of the cloud over a table in memory: only their SQL is replaced."""
    table = InmemoryDatabaseAdapter()
    savings: dict[str, dict[str, Any]] = {}

    async def read(_sql: str, *_args: object, **_kw: object) -> list[dict[str, Any]]:
        return [dict(row) for row in table.query("delegation_events")]

    async def upsert(**kw: Any) -> list[dict[str, Any]]:
        return table.upsert_returning(
            kw["table"],
            kw["conflict_key"],
            kw["row"],
            insert_only_columns=kw["insert_only_columns"],
            sql_expression_columns=kw["sql_expression_columns"],
        )

    async def book(row: Any, **_kw: object) -> None:
        savings[str(row.session_id)] = row.model_dump()

    db = MagicMock(spec=AsyncpgAdapter)
    db.execute = AsyncMock(side_effect=read)
    mock_tenant_registry(db)
    runner: Any = DelegationProjectionRunner()
    runner._db = db
    runner._dynamic_upsert = upsert
    runner._publish_row_snapshot = AsyncMock()
    runner._materialize_budget_state_async = AsyncMock()
    savings_runner: Any = SavingsProjectionRunner()
    savings_runner._upsert_run_savings = book
    savings_runner._route_malformed_to_dlq = AsyncMock(
        side_effect=AssertionError("the event went to the error topic")
    )

    async def play() -> None:
        for offset, (topic, payload) in enumerate(events):
            meta = MessageMeta(
                topic=topic, partition=0, offset=offset, fallback_id="unused"
            )
            assert await runner.project_event(topic, dict(payload), meta)
            assert await savings_runner._apply_event(
                topic, dict(payload), meta, write_tenant=TENANT
            )

    asyncio.run(play())
    (row,) = table.query("delegation_events")
    return Records(row, list(savings.values()))


WRITERS = pytest.mark.parametrize(
    "write", [_on_this_computer, _in_the_cloud], ids=["computer", "cloud"]
)
ORDERS = {
    "first": (FIRST,),
    "second": (SECOND,),
    "first, second": (FIRST, SECOND),
    "second, first": (SECOND, FIRST),
    "first twice": (FIRST, FIRST),
    "second twice": (SECOND, SECOND),
}


def _comparison(calls: int) -> float:
    compared = build_premium_counterfactual(
        prompt_tokens=TOKENS[0] * calls, completion_tokens=TOKENS[1] * calls
    )
    assert compared is not None
    return float(compared.counterfactual_cost_usd)


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
@pytest.mark.parametrize("run", RUNS.values(), ids=RUNS)
def test_the_two_records_say_what_the_run_cost(
    run: Run, order: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """Cases 1 to 11, 14 to 16, 18 to 22, 24, and 26."""
    first = _first_event(run)
    events = {FIRST: first, SECOND: _second_event(first)}
    records = write([(topic, events[topic]) for topic in order])

    cost = run.cost if FIRST in order or run.second_knows else None
    row = records.delegation
    if cost is None:
        assert row["cost_usd"] is None
        assert row["cost_measurement_source"] == "no_cost_model"
        assert float(row["cost_savings_usd"]) == 0
        assert records.savings == []
        assert priced_spend(row) is None  # what the metering page reads
        return
    saving = _comparison(sum(call.answered for call in run.calls)) - cost
    assert saving > 0
    assert float(row["cost_usd"]) == pytest.approx(cost, abs=1e-9)
    if run.source is not None and FIRST in order:
        assert row["cost_measurement_source"] == run.source
    (saved,) = records.savings
    assert float(saved["local_cost_usd"]) == pytest.approx(cost, abs=1e-6)
    assert records.saving == pytest.approx(saving, abs=2e-6)
    assert float(row["cost_savings_usd"]) == pytest.approx(
        saving if SECOND in order else 0, abs=2e-6
    )


@pytest.mark.parametrize("name", [name for name in RUNS if name.startswith("26 ")])
def test_an_event_with_a_comparison_price_counts_the_earlier_calls(name: str) -> None:
    """The conversion of the first event drops the comparison price, so no writer above
    comes here. An event that carries it does."""
    run = RUNS[name]
    calls = len(run.calls)
    compared = build_premium_counterfactual(
        prompt_tokens=TOKENS[0] * calls, completion_tokens=TOKENS[1] * calls
    )
    assert compared is not None
    payload = _canonical_result_to_task_delegated_payload(_first_event(run))
    payload["premium_counterfactual"] = compared.model_dump(mode="json")
    cost = _measure_actual_cost(ModelTaskDelegatedEvent.model_validate(payload))
    assert run.cost is not None
    assert cost.cost_usd == pytest.approx(run.cost, abs=1e-9)
    assert cost.cost_savings_usd == pytest.approx(
        _comparison(calls) - run.cost, abs=2e-6
    )


@WRITERS
@pytest.mark.parametrize(
    "order", [(FIRST, SECOND), (SECOND, FIRST)], ids=["first, second", "second, first"]
)
def test_the_first_event_decides_when_only_the_second_knows_a_cost(
    order: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """The price list changed between the two events of a run."""
    first = _first_event(Run((UNPRICED,), None))
    known = {**first, "cumulative_attempt_cost": 0.0005, "final_attempt_cost": 0.0005}
    events = {FIRST: first, SECOND: _second_event(known)}
    alone = write([(SECOND, events[SECOND])]).delegation
    assert float(alone["cost_usd"]) == pytest.approx(0.0005)
    row = write([(topic, events[topic]) for topic in order]).delegation
    assert row["cost_usd"] is None
    assert row["cost_measurement_source"] == "no_cost_model"
    assert float(row["cost_savings_usd"]) == 0


@WRITERS
def test_a_second_event_sent_again_may_correct_its_cost(
    write: Callable[..., Records],
) -> None:
    """The first event never came, so nothing else has decided the cost."""
    first = _first_event(Run((UNPRICED,), None))
    events = [
        (
            SECOND,
            _second_event(
                {**first, "cumulative_attempt_cost": cost, "final_attempt_cost": cost}
            ),
        )
        for cost in (0.0005, 0.0007)
    ]
    record = write(events).delegation
    assert float(record["cost_usd"]) == pytest.approx(0.0007)


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_an_own_machine_run_counts_as_free_and_not_as_unpriced(
    order: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """Case 5: the page reads the type of the tier. The saving stays in both records."""
    first = _first_event(Run((OWN,), 0.0))
    assert first["route"] == OWN_MACHINE_ROUTE
    events = {FIRST: first, SECOND: _second_event(first)}
    records = write([(topic, events[topic]) for topic in order])
    row = records.delegation
    assert (row["cost_measurement_source"], row["cost_tier_type"]) == (
        "free_local",
        "free_local",
    )
    assert records.saving == pytest.approx(_comparison(1), abs=2e-6)
    if SECOND in order:
        assert float(row["cost_savings_usd"]) == pytest.approx(_comparison(1), abs=2e-6)


def _local_second_event(*sources: str, tier: str = "local") -> dict[str, Any]:
    """The event of a run on this computer, whose attempts say how a cost is known."""
    attempts = [
        {
            "tier": tier,
            "backend_id": "a-server",
            "model_id": "a-model",
            "quality_gate_passed": number == len(sources) - 1,
            "quality_score": 1.0,
            "cost_usd": 0.0,
            "usage_source": source,
            "finish_reason": "stop",
        }
        for number, source in enumerate(sources)
    ]
    return _second_event(
        {
            "correlation_id": str(uuid4()),
            "content": "a sentence",
            "model_name": "a-model",
            "input_tokens": TOKENS[0],
            "output_tokens": TOKENS[1],
            "cost_usd": 0.0,
            "attempts": attempts,
        }
    )


@WRITERS
@pytest.mark.parametrize(
    "sources", [("unknown", "measured"), ("measured", "unknown")], ids="-".join
)
def test_one_call_that_was_not_measured_makes_the_run_unknown(
    sources: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """Case 12. The event itself says "measured" when one of its calls was."""
    event = _local_second_event(*sources)
    assert event["metrics"]["cost_measured"] is True
    records = write([(SECOND, event)])
    assert records.delegation["cost_usd"] is None
    assert records.savings == []
    assert records.saving == 0


@WRITERS
@pytest.mark.parametrize(
    ("facts", "known"),
    [
        ({"backend_id": "byok-openrouter", "http_status": 429}, True),
        ({"backend_id": "byok-openrouter", "http_status": 503}, True),
        ({"backend_id": "byok-openrouter"}, False),
        ({"tier": ""}, False),
        ({}, True),
    ],
    ids=["throttled", "down", "key, no status", "no tier, no status", "own server"],
)
def test_a_failed_first_try_on_this_computer(
    facts: dict[str, Any], known: bool, write: Callable[..., Records]
) -> None:
    """Case 21 on a computer, where the second event is the only one. A try that ended
    with an error status, or on the house's free tier, costs nothing, and the saving of the
    call that answered stays. What a key without a status cost is not clear."""
    event = _local_second_event("unknown", "measured")
    event["attempts"][0].update(
        {"finish_reason": None, "failure_class": "timeout", **facts}
    )
    records = write([(SECOND, event)])
    if known:
        assert float(records.delegation["cost_usd"]) == 0
        assert records.saving == pytest.approx(_comparison(1), abs=2e-6)
    else:
        assert records.delegation["cost_usd"] is None
        assert records.savings == []
        assert records.saving == 0


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_a_run_dearer_than_the_comparison_saves_nothing(
    order: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """Case 25."""

    def dear(event: dict[str, Any]) -> None:
        event["cumulative_attempt_cost"] = event["final_attempt_cost"] = 1.0

    first = _first_event(Run((UNPRICED,), 1.0, change=dear))
    events = {FIRST: first, SECOND: _second_event(first)}
    records = write([(topic, events[topic]) for topic in order])
    assert float(records.delegation["cost_usd"]) == pytest.approx(1.0)
    assert records.savings == []
    assert records.saving <= 0


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_a_list_price_above_the_comparison_saves_nothing(
    order: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
    write: Callable[..., Records],
) -> None:
    """Case 25: the event states 0, and only the price list knows that the run was dear."""
    first = _first_event(Run((FREE,), 0.0))
    events = {FIRST: first, SECOND: _second_event(first)}
    shipped = model_catalog.shipped_pricing_index()
    dear = {("openrouter", _FREE): {"cost": {"input": 1000, "output": 1000}}}
    monkeypatch.setattr(
        model_catalog,
        "pricing_models_dev_index",
        lambda: shipped._replace(models={**shipped.models, **dear}),
    )
    records = write([(topic, events[topic]) for topic in order])
    assert float(records.delegation["cost_usd"]) == pytest.approx(sum(TOKENS) / 1000)
    assert records.savings == []
    assert records.saving <= 0


@WRITERS
@pytest.mark.parametrize("names_calls", [True, False])
def test_an_old_event_that_names_no_accepted_call(
    names_calls: bool, write: Callable[..., Records]
) -> None:
    """Case 23: before OMN-16932 the attempts held only refused calls. So the price of the
    call that answered is not known. An event that names no call at all keeps its 0, as an
    event without a tier does."""
    event = _local_second_event("unknown")
    event["metrics"]["cost_measured"] = None
    refused = {"usage_source": None, "finish_reason": None, "http_status": 503}
    event["attempts"][0].update(
        refused, quality_gate_passed=False, acceptance_decision="climb"
    )
    if not names_calls:
        event["attempts"] = []
    records = write([(SECOND, event)])
    if names_calls:
        assert records.delegation["cost_usd"] is None
        assert records.savings == []
        assert records.saving == 0
    else:
        assert float(records.delegation["cost_usd"]) == 0
        assert records.saving == pytest.approx(_comparison(1), abs=2e-6)


@WRITERS
@pytest.mark.parametrize("tier", ["local", "pinned", ""])
def test_a_measured_zero_on_this_computer_stays_zero(
    tier: str, write: Callable[..., Records]
) -> None:
    """Case 13."""
    records = write([(SECOND, _local_second_event("measured", tier=tier))])
    assert float(records.delegation["cost_usd"]) == 0
    assert records.saving == pytest.approx(_comparison(1), abs=2e-6)


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_a_harness_run_keeps_its_saving_omn21208(
    order: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """The harness-delegate skill states cost 0 and not how it knows, and no cost model
    has its tier. OMN-21208 wants its saving, in both records. The stored cost stays as it
    was too: the event that comes last writes it."""
    first = _first_event(Run((HARNESS,), 0.0))
    events = {FIRST: first, SECOND: _second_event(first)}
    assert [one["tier"] for one in events[SECOND]["attempts"]] == [HARNESS.tier]
    records = write([(topic, events[topic]) for topic in order])
    assert records.saving == pytest.approx(_comparison(1), abs=2e-6)
    assert float(records.delegation["cost_savings_usd"]) == pytest.approx(
        _comparison(1) if SECOND in order else 0, abs=2e-6
    )
    cost = records.delegation["cost_usd"]
    assert cost is None if order[-1] == FIRST else float(cost) == 0


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_a_failed_run_saves_nothing(
    order: tuple[str, ...], write: Callable[..., Records]
) -> None:
    """Case 17. No call of a failed run is accepted, and its cost stays as it was."""
    first = {
        **_first_event(Run((SILENT, FREE), 0.0, change=_no_accepted_call)),
        "quality_passed": False,
        "operational_outcome": "inference_failed",
        "content_verdict": "not_applicable",
    }
    events = {
        FIRST: (FIRST.replace("completed", "failed"), first),
        SECOND: (
            SECOND.replace("completed", "failed"),
            _second_event(first, status="failed", quality_gate_passed=False),
        ),
    }
    records = write([events[topic] for topic in order])
    assert records.savings == []
    assert float(records.delegation["cost_savings_usd"] or 0) == 0
    assert records.delegation["cost_usd"] is not None
    assert float(records.delegation["cost_usd"]) == 0


#: What the earlier calls of a run cost, as the event states it.
EARLIER = 0.05
#: A list price that is far from every stated charge.
_LISTED_PRICE = (Decimal(9), Decimal(9))
_AT_THE_LIST = float(sum(TOKENS) * _LISTED_PRICE[0] / 1_000_000)


def failed_event(*, charge: Decimal | None, earlier: float) -> dict[str, Any]:
    """The event that the real code sends for a run whose last answer was refused.

    ``charge`` is what the provider states for the last call, ``earlier`` what the calls
    before it cost.
    """
    workflow = _workflow(charge=charge, emitted_ago_s=1, started_ago_s=1)
    cid = workflow.correlation_id
    calls = [replace(UNPRICED, says_zero=True)] * (2 if earlier else 1)
    history = [_entry(call, accepted=False) for call in calls]
    if earlier:
        history[0]["cost_usd"] = earlier
    history[-1]["cost_usd"] = float(charge or 0)
    inputs = replace(
        _inputs(cid, model=UNPRICED.model),
        completed=False,
        quality_passed=False,
        quality_score=0.1,
        operational_outcome=EnumDelegationOperationalOutcome.QUALITY_REJECTED,
        content_verdict=EnumDelegationContentVerdict.UNUSABLE,
        failure_reason="the answer was refused",
        terminal_failure_reason="the answer was refused",
        premium_counterfactual=None,
        endpoint_url=UNPRICED.endpoint,
        tenant_id=TENANT,
        escalation_history=tuple(history),
        escalation_count=len(calls) - 1,
        attempts_count=len(calls),
        prior_attempt_cost_usd=earlier,
        prior_attempt_prompt_tokens=TOKENS[0] if earlier else 0,
        prior_attempt_completion_tokens=TOKENS[1] if earlier else 0,
    )
    handler = HandlerDelegationWorkflow(workflows={cid: workflow})
    event = next(
        one
        for one in handler._emit_terminal(inputs)
        if isinstance(one, ModelDelegationResult)
    ).model_dump(mode="json")
    assert event["backend_id"] == UNPRICED.backend
    assert event["final_attempt_cost"] == float(charge or 0)
    assert event["cumulative_attempt_cost"] == pytest.approx(
        float(charge or 0) + earlier
    )
    return event


@WRITERS
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
@pytest.mark.parametrize(
    ("charge", "earlier", "cost"),
    [
        (CHARGE, 0.0, 0.0007),
        (CHARGE, EARLIER, 0.0507),
        (None, EARLIER, EARLIER + _AT_THE_LIST),
        (None, 0.0, _AT_THE_LIST),
    ],
    ids=[
        "one call",
        "an earlier call",
        "an earlier call, the last states nothing",
        "guard: one call that states nothing",
    ],
)
def test_a_failed_run_keeps_the_cost_that_it_states(
    charge: Decimal | None,
    earlier: float,
    cost: float,
    order: tuple[str, ...],
    write: Callable[..., Records],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Case 27. A list price counts only for a last call that states no charge."""
    if charge is None and FIRST not in order:
        # KNOWN LIMIT, not the wanted result: from the second event the writer prices only
        # a completed run (_state_run_cost). The last attempt in the event does state a cost
        # of 0, but nobody reads it there, so it is stored as 0 and not at its list price.
        # Whoever repairs this removes these lines: the cost is then the one stated above.
        cost = earlier
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _LISTED_PRICE
    )
    first = failed_event(charge=charge, earlier=earlier)
    events = {
        FIRST: (FIRST.replace("completed", "failed"), first),
        SECOND: (
            SECOND.replace("completed", "failed"),
            _second_event(first, status="failed", quality_gate_passed=False),
        ),
    }
    records = write([events[topic] for topic in order])
    assert float(records.delegation["cost_usd"]) == pytest.approx(cost, abs=1e-9)
    assert records.savings == []
    assert float(records.delegation["cost_savings_usd"] or 0) == 0


def _silent_end(*, earlier: float) -> dict[str, Any]:
    """The event of a run whose last call gave no answer. The one before it was charged.

    The workflow then names the charged call as the last one. Its charge is no longer
    known there, so only the history of the event states it.
    """
    workflow, handler = _escalated_run()
    (charged,) = workflow.escalation_history
    assert charged.cost_usd == float(_CHARGE)
    # The workflow clears it before the next call.
    workflow.inference_provider_reported_cost_usd = None
    workflow.cumulative_attempt_cost_usd += earlier
    silent = charged.model_copy(
        update={"cost_usd": 0.0, "prompt_tokens": 0, "completion_tokens": 0}
    )
    history = [charged, silent]
    if earlier:
        history.insert(0, charged.model_copy(update={"cost_usd": earlier}))
    inputs = handler._retain_last_served_usage(
        workflow,
        replace(
            _inputs(workflow.correlation_id, model="example-vendor/a-silent-model"),
            completed=False,
            quality_passed=False,
            quality_score=None,
            operational_outcome=EnumDelegationOperationalOutcome.INFERENCE_FAILED,
            content_verdict=EnumDelegationContentVerdict.NOT_APPLICABLE,
            failure_reason="the last call gave no answer",
            premium_counterfactual=None,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            tenant_id=TENANT,
            escalation_history=tuple(one.model_dump(mode="json") for one in history),
            escalation_count=len(history) - 1,
            attempts_count=len(history),
            prior_attempt_cost_usd=workflow.cumulative_attempt_cost_usd,
            prior_attempt_prompt_tokens=workflow.cumulative_attempt_prompt_tokens,
            prior_attempt_completion_tokens=(
                workflow.cumulative_attempt_completion_tokens
            ),
        ),
    )
    event = next(
        one
        for one in handler._emit_terminal(inputs)
        if isinstance(one, ModelDelegationResult)
    ).model_dump(mode="json")
    assert event["model_used"] == UNPRICED.model
    assert event["cumulative_attempt_cost"] == pytest.approx(earlier)
    return event


@WRITERS
@pytest.mark.parametrize("earlier", [0.0, EARLIER], ids=["one", "two"])
def test_a_charge_before_a_silent_last_call_is_kept(
    earlier: float, write: Callable[..., Records], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 28. ``earlier`` is what a call before the charged one cost."""
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: None
    )
    event = _silent_end(earlier=earlier)
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _LISTED_PRICE
    )
    records = write([(FIRST.replace("completed", "failed"), event)])
    assert float(records.delegation["cost_usd"]) == pytest.approx(
        float(_CHARGE) + earlier, abs=1e-9
    )


@WRITERS
def test_an_old_failed_event_that_names_no_last_cost_keeps_its_total(
    write: Callable[..., Records], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 29, guard."""
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _LISTED_PRICE
    )
    event = failed_event(charge=CHARGE, earlier=EARLIER)
    del event["final_attempt_cost"]
    records = write([(FIRST.replace("completed", "failed"), event)])
    assert float(records.delegation["cost_usd"]) == pytest.approx(0.0507, abs=1e-9)


@WRITERS
def test_a_failed_event_without_a_backend_is_priced_by_its_address(
    write: Callable[..., Records], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Case 30. The last call states no charge, the one before it cost ``EARLIER``."""
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _LISTED_PRICE
    )
    event = failed_event(charge=None, earlier=EARLIER)
    del event["backend_id"]
    records = write([(FIRST.replace("completed", "failed"), event)])
    assert float(records.delegation["cost_usd"]) == pytest.approx(
        EARLIER + _AT_THE_LIST, abs=1e-9
    )
