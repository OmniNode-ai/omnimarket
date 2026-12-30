# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A re-ask after a length refusal states the refused count and keeps the model (OMN-18925).

The second ask states the limit and how far the refused answer ran, numbers
only. A first miss of a small lead model is asked of that model again before the
run moves to the next one.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from omnimarket.inference.task_class_authority import resolve_quality_rule
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_quality_gate_intent import (
    ModelQualityGateIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from tests.unit.delegation.test_reask_states_length_limit_omn18925 import (
    _REFUSAL,
    _SOURCE,
    _added_by_each_reask,
    _added_by_reask,
    _long_answer,
    _marked,
    _routing_decision,
)

pytestmark = pytest.mark.unit

_LEAD = "local-lead-backend"


@pytest.mark.asyncio
async def test_reask_states_the_refused_word_count() -> None:
    answer = _long_answer(4)
    added = await _added_by_reask(f"{_SOURCE} Use at most 17 words.", answer)

    assert f"had {len(answer.split())} words." in added


@pytest.mark.asyncio
async def test_reask_states_the_refused_sentence_count() -> None:
    added = await _added_by_reask(
        f"{_SOURCE} Answer in at most two sentences.", _long_answer(5)
    )

    assert "had 5 sentences." in added


@pytest.mark.asyncio
async def test_reask_after_another_refusal_states_no_count() -> None:
    added = await _added_by_reask(f"{_SOURCE} Use at most 40 words.", _REFUSAL)

    assert "refused answer had" not in added


async def _excluded_after_each_refusal(
    monkeypatch: pytest.MonkeyPatch, answers: list[str]
) -> list[tuple[str, ...]]:
    """The backends each re-route excludes, the lead rung serving every ask."""
    monkeypatch.setattr(
        handler_delegation_workflow, "lead_backend_refs", lambda: frozenset({_LEAD})
    )
    cid = uuid4()
    handler = HandlerDelegationWorkflow()
    await handler.handle(
        ModelDelegationRequest(
            prompt=f"{_SOURCE} Use at most 17 words.",
            task_type="summarization",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
        )
    )
    excluded: list[tuple[str, ...]] = []
    for attempt, answer in enumerate(answers):
        decision = _routing_decision(cid, f"backend-{attempt}").model_copy(
            update={"selected_backend_ref": _LEAD}
        )
        await handler.handle(decision)
        gate_intent = next(
            e
            for e in await handler.handle(
                ModelInferenceResponseData(
                    correlation_id=cid,
                    content=_marked(answer),
                    model_used="test-model",
                    latency_ms=50,
                )
            )
            if isinstance(e, ModelQualityGateIntent)
        )
        (route,) = [
            e
            for e in await handler.handle(
                HandlerQualityGateIntent().handle(gate_intent)
            )
            if isinstance(e, ModelRoutingIntent)
        ]
        excluded.append(route.excluded_backend_refs)
    return excluded


@pytest.mark.asyncio
async def test_a_first_length_miss_is_asked_of_the_same_model_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = await _excluded_after_each_refusal(
        monkeypatch, [_long_answer(4), _long_answer(4)]
    )

    assert _LEAD not in first
    assert _LEAD in second


@pytest.mark.asyncio
async def test_a_lead_miss_for_another_cause_still_moves_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (first,) = await _excluded_after_each_refusal(monkeypatch, [_REFUSAL])

    assert _LEAD in first


@pytest.mark.asyncio
async def test_a_refusal_that_names_no_count_states_the_limit_alone() -> None:
    (added,) = await _added_by_each_reask(
        f"{_SOURCE} Use at most 17 words.",
        [_marked(_long_answer(4))],
        restate=lambda verdict: verdict.model_copy(
            update={
                "rule_evaluations": tuple(
                    rule.model_copy(update={"detail": "the prompt allows at most 17"})
                    if rule.rule == "within_word_limit"
                    else rule
                    for rule in verdict.rule_evaluations
                    if rule.rule != "concise"
                )
            }
        ),
    )

    assert "at most 17 words" in added
    assert "refused answer had" not in added


@pytest.mark.asyncio
async def test_reask_states_the_count_beside_the_class_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = resolve_quality_rule("concise")
    assert rule is not None
    assert rule.threshold is not None
    resolve_bar = handler_delegation_workflow.resolve_required_bar_authority
    monkeypatch.setattr(
        handler_delegation_workflow,
        "resolve_required_bar_authority",
        lambda **kwargs: replace(resolve_bar(**kwargs), required_bar=0.85),
    )
    answer = _long_answer(rule.threshold // 10)

    added = await _added_by_reask(_SOURCE, answer, ("concise", "semantic_adequacy"))

    assert f"had {len(answer.split())} words." in added
