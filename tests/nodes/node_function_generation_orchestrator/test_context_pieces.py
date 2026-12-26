# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each question names its pieces; only a paired trial claims; an unhelpful piece is left out (OMN-13651).

Every expected value here is worked by hand from the ticket's criteria, never taken from a run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.enums.enum_context_factor import EnumContextFactor

from omnimarket.events.capsule_feedback import (
    EnumRowAttributionClass,
    ModelScoredRuntimeRow,
)
from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation import (
    EnumRunOutcome,
    ModelGenerationEnded,
    ModelGenerationTaskRequested,
    ModelStoredPieceScore,
    ModelSuppliedPiece,
    ModelTestRunRequest,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
)
from omnimarket.nodes.node_capsule_effectiveness_feedback_reducer.handlers.handler_capsule_effectiveness_feedback import (
    HandlerCapsuleEffectivenessFeedback,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers import (
    HandlerFunctionGenerationOrchestrator,
    handler_function_generation_orchestrator,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import pieces, render
from omnimarket.projection.protocol_database import DatabaseAdapter
from tests.nodes.node_function_generation_reducer.generation_fixtures import (
    RIGHT,
    SOURCE,
    answer,
    run_request,
    run_tests,
)

_HINT = ModelSuppliedPiece(
    factor=EnumContextFactor.ADRS,
    content="Hint: keep every amount a whole number.",
    source_artifact="docs/hint.md",
    source_commit="1" * 40,
)
_HINT_HASH = pieces.content_hash(_HINT.content)
_FUNCTIONS = 4


@pytest.fixture(autouse=True)
def _no_runs_from_another_test() -> None:
    handler_function_generation_orchestrator.RUNS.clear()


def _node() -> HandlerFunctionGenerationOrchestrator:
    limits = ModelFunctionGenerationOverlay(
        max_tries_without_progress=3,
        max_unserved_calls=1,
        max_call_wait_seconds=60,
    )
    return HandlerFunctionGenerationOrchestrator(limits=lambda: limits)


def _drive(
    request: Any,
    *,
    needs_hint: tuple[str, ...] = (),
    hurt_by_hint: tuple[str, ...] = (),
    other_model_without: bool = False,
    unserved: str = "",
) -> list[Any]:
    """Run to the end. A function in ``needs_hint`` is answered right only when asked with the hint."""
    node = _node()
    queue: list[Any] = node.handle(request)
    sent: list[Any] = []
    tasks: dict[Any, ModelGenerationTaskRequested] = {}
    while queue:
        message = queue.pop(0)
        sent.append(message)
        if isinstance(message, ModelDelegationRequest):
            task = next(
                e
                for e in queue
                if isinstance(e, ModelGenerationTaskRequested)
                and e.task_correlation_id == message.correlation_id
            )
            tasks[message.correlation_id] = task
            hinted = _HINT.content in message.prompt
            body = RIGHT[task.function]
            if (task.function in needs_hint and not hinted) or (
                task.function in hurt_by_hint and hinted
            ):
                body = "return None"
            result = answer(message.correlation_id, body)
            if other_model_without and not hinted:
                result = result.model_copy(update={"model_used": "another"})
            if task.function == unserved and not hinted:
                result = result.model_copy(update={"content": ""})
            queue.extend(node.handle(result))
        elif isinstance(message, ModelTestRunRequest):
            verdict = run_tests(message)
            queue.extend(node.handle(verdict))
    return sent


def _of(sent: list[Any], kind: type) -> list[Any]:
    return [m for m in sent if isinstance(m, kind)]


def _request(**update: Any) -> Any:
    return run_request().model_copy(update=update)


def _trial(**how: Any) -> list[Any]:
    return _drive(_request(optional_pieces=(_HINT,), trial_piece=_HINT_HASH), **how)


class _Store(DatabaseAdapter):
    def __init__(self) -> None:
        self.rows: list[dict[str, object]] = []

    def upsert(self, table: str, conflict_key: str, row: dict[str, object]) -> bool:
        self.rows.append(row)
        return True

    def query(
        self, table: str, filters: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        return []


def _stored(rows: list[ModelScoredRuntimeRow]) -> list[dict[str, object]]:
    store = _Store()
    for row in rows:
        HandlerCapsuleEffectivenessFeedback().project(row, store)
    return store.rows


def test_every_piece_is_named_and_stored_by_the_package_hash() -> None:
    sent = _drive(run_request())
    first = _of(sent, ModelGenerationTaskRequested)[0]
    prompt = _of(sent, ModelDelegationRequest)[0].prompt
    # example, task, requirements, present code, instruction
    assert [p.factor.value for p in first.context_pieces] == [
        "exemplar",
        "invariants",
        "invariants",
        "repo_state",
        "invariants",
    ]
    assert all(
        p.content_hash and p.source_artifact and p.source_commit
        for p in first.context_pieces
    )
    assert first.context_pieces[0].content_hash == pieces.content_hash(render.EXEMPLAR)
    assert prompt.startswith(render.EXEMPLAR)
    assert first.context_pieces[1].source_artifact == SOURCE.source_artifact
    assert first.context_package_hash == pieces.package_hash(first.context_pieces)
    runs = handler_function_generation_orchestrator.RUNS
    stored = runs[first.run_id].packages[first.context_package_hash]
    assert stored == first.context_pieces
    reordered = tuple(reversed(first.context_pieces))
    assert pieces.package_hash(reordered) != first.context_package_hash


@pytest.mark.parametrize(
    "update",
    [
        {"source": None},
        {"source": SOURCE.model_copy(update={"source_commit": ""})},
        {"optional_pieces": (_HINT.model_copy(update={"source_artifact": ""}),)},
        {"optional_pieces": (_HINT.model_copy(update={"source_commit": ""}),)},
    ],
)
def test_every_piece_is_named_or_no_model_is_called(update: dict[str, Any]) -> None:
    sent = _drive(_request(**update))
    assert not _of(sent, ModelDelegationRequest)
    (end,) = _of(sent, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.REFUSED
    assert "source" in end.error


@pytest.mark.parametrize(
    ("how", "score"),
    [
        ({"needs_hint": ("line_total", "discounted", "receipt", "cart_total")}, 1.0),
        ({"needs_hint": ("line_total", "discounted", "receipt")}, 0.875),
        ({}, 0.5),
        ({"hurt_by_hint": ("line_total", "discounted")}, 0.25),
    ],
)
def test_only_a_paired_trial_claims(how: dict[str, Any], score: float) -> None:
    sent = _trial(**how)
    assert len(_of(sent, ModelDelegationRequest)) == 2 * _FUNCTIONS
    (row,) = _of(sent, ModelScoredRuntimeRow)
    assert row.attribution_class is EnumRowAttributionClass.CONTROLLED_INTERVENTION
    assert (row.final_success_rate, row.validity_scope) == (
        score,
        "paired:function_generation",
    )
    assert row.content == _HINT.content
    (stored,) = _stored([row])
    assert stored["success_rate"] == score
    (end,) = _of(sent, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.TRIAL_JUDGED


def test_only_a_paired_trial_claims_after_asking_both_ways() -> None:
    """A piece already measured as no help is still in the arm that measures it again."""
    sent = _drive(
        _request(
            optional_pieces=(_HINT,),
            trial_piece=_HINT_HASH,
            stored_scores=(_hint_score(0.5),),
        )
    )
    asked = [_HINT.content in r.prompt for r in _of(sent, ModelDelegationRequest)]
    assert (asked.count(True), asked.count(False)) == (_FUNCTIONS, _FUNCTIONS)


def test_only_a_paired_trial_claims_not_across_two_models() -> None:
    sent = _trial(needs_hint=("line_total",), other_model_without=True)
    (row,) = _of(sent, ModelScoredRuntimeRow)
    assert row.attribution_class is EnumRowAttributionClass.OBSERVATIONAL
    assert _stored([row]) == []


def test_only_a_paired_trial_claims_nothing_when_a_call_was_not_served() -> None:
    sent = _trial(unserved="line_total")
    assert not _of(sent, ModelScoredRuntimeRow)
    (end,) = _of(sent, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.UNSERVED


def test_only_a_paired_trial_claims_on_the_declared_topic() -> None:
    declared = yaml.safe_load(
        (
            Path(handler_function_generation_orchestrator.__file__).parents[1]
            / "contract.yaml"
        ).read_text(encoding="utf-8")
    )
    (row,) = _of(_trial(), ModelScoredRuntimeRow)
    event_type = type(row).__name__.removeprefix("Model")
    (topic,) = [
        e["topic"]
        for e in declared["published_events"]
        if e["event_type"] == event_type
    ]
    assert topic == "onex.evt.omnimarket.context-roi-runtime-row-scored.v1"
    assert topic in declared["event_bus"]["publish_topics"]


def test_only_a_paired_trial_claims_so_an_ordinary_run_changes_no_score() -> None:
    sent = _drive(_request(optional_pieces=(_HINT,)))
    rows = _of(sent, ModelScoredRuntimeRow)
    assert [r.factor.value for r in rows] == ["exemplar", "adrs"]
    assert {r.attribution_class for r in rows} == {
        EnumRowAttributionClass.OBSERVATIONAL
    }
    assert _stored(rows) == []


def _score(
    piece_factor: EnumContextFactor,
    artifact: str,
    commit: str,
    rate: float,
    scope: str = "paired:function_generation",
) -> ModelStoredPieceScore:
    return ModelStoredPieceScore(
        factor=piece_factor,
        source_artifact=artifact,
        source_commit=commit,
        success_rate=rate,
        validity_scope=scope,
    )


def _first_prompt(*scores: ModelStoredPieceScore) -> tuple[str, list[str]]:
    node = _node()
    sent = node.handle(_request(optional_pieces=(_HINT,), stored_scores=tuple(scores)))
    queue = list(sent)
    while not _of(queue, ModelDelegationRequest):
        queue.extend(node.handle(run_tests(queue.pop(0))))
    task = _of(queue, ModelGenerationTaskRequested)[0]
    return _of(queue, ModelDelegationRequest)[0].prompt, [
        p.factor.value for p in task.context_pieces
    ]


def _hint_score(rate: float, scope: str = "paired:x") -> ModelStoredPieceScore:
    return _score(_HINT.factor, _HINT.source_artifact, _HINT.source_commit, rate, scope)


@pytest.mark.parametrize(
    ("scores", "sent"),
    [
        ((), True),
        ((_hint_score(1.0),), True),
        ((_hint_score(0.625),), True),
        ((_hint_score(0.5),), False),
        ((_hint_score(0.25),), False),
        # A plain success rate is no measure of help.
        ((_hint_score(0.0, "repo:omnimarket"),), True),
    ],
)
def test_unhelpful_piece_is_left_out(
    scores: tuple[ModelStoredPieceScore, ...], sent: bool
) -> None:
    prompt, factors = _first_prompt(*scores)
    assert (_HINT.content in prompt) is sent
    assert ("adrs" in factors) is sent


def test_unhelpful_piece_is_left_out_but_never_a_required_one() -> None:
    required = [
        _score(f, SOURCE.source_artifact, SOURCE.source_commit, 0.0)
        for f in pieces.REQUIRED_FACTORS
    ]
    prompt, factors = _first_prompt(*required)
    assert "Task: " in prompt
    assert "numbered requirements" in prompt
    assert factors.count("invariants") == 3
    assert "repo_state" in factors
