# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Each question names its pieces; only a paired trial claims; an unhelpful piece is left out (OMN-13651).

Every expected value here is worked by hand from the ticket's criteria, never taken from a run.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from omnibase_core.enums.enum_context_factor import EnumContextFactor

from omnimarket.events.capsule_feedback import (
    EnumRowAttributionClass,
    ModelScoredRuntimeRow,
)
from omnimarket.models.context_selection.model_selection_request import (
    ModelContextCandidate,
    ModelContextSelectionRequest,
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
from omnimarket.nodes.node_context_selection_policy_compute.handlers.handler_context_selection_policy import (
    HandlerContextSelectionPolicy,
)
from omnimarket.nodes.node_function_generation_orchestrator.handlers import (
    HandlerFunctionGenerationOrchestrator,
    handler_function_generation_orchestrator,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import pieces, render
from omnimarket.nodes.node_function_generation_reducer.handlers.decisions import (
    measured_state,
)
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


def _node(min_paired_cases: int | None = 4) -> HandlerFunctionGenerationOrchestrator:
    limits = ModelFunctionGenerationOverlay(
        max_tries_without_progress=3,
        max_unserved_calls=1,
        max_call_wait_seconds=60,
    ).model_copy(update={"min_paired_cases": min_paired_cases})
    return HandlerFunctionGenerationOrchestrator(limits=lambda: limits)


def _drive(
    request: Any,
    *,
    needs_hint: tuple[str, ...] = (),
    hurt_by_hint: tuple[str, ...] = (),
    other_model_without: bool = False,
    unserved: str = "",
    model: str = "recorded",
    wrong: tuple[str, ...] = (),
) -> list[Any]:
    """Run to the end. A function in ``needs_hint`` is answered right only when asked with the hint."""
    node = _node()
    helper = (request.optional_pieces or (_HINT,))[0].content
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
            hinted = helper in message.prompt
            body = RIGHT[task.function]
            if (task.function in needs_hint and not hinted) or (
                task.function in hurt_by_hint and hinted
            ):
                body = "return None"
            if task.function in wrong:
                body = "return None"
            result = answer(message.correlation_id, body).model_copy(
                update={"model_used": model}
            )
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
            stored_scores=(_hint_score(0.25),),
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


def _first_prompt(
    *scores: ModelStoredPieceScore,
    offered: tuple[ModelSuppliedPiece, ...] = (_HINT,),
    model: str = "recorded",
    min_paired_cases: int | None = 4,
) -> tuple[str, list[str]]:
    node = _node(min_paired_cases)
    sent = node.handle(
        _request(optional_pieces=offered, stored_scores=tuple(scores), model=model)
    )
    queue = list(sent)
    while not _of(queue, ModelDelegationRequest):
        queue.extend(node.handle(run_tests(queue.pop(0))))
    task = _of(queue, ModelGenerationTaskRequested)[0]
    return _of(queue, ModelDelegationRequest)[0].prompt, [
        p.factor.value for p in task.context_pieces
    ]


def _keyed_scope(piece: ModelSuppliedPiece, **other: Any) -> str:
    """The stored scope of one study, written out by hand."""
    key = {
        "piece_id": getattr(piece, "piece_id", "")
        or pieces.content_hash(piece.content),
        "content_revision": pieces.content_hash(piece.content),
        "job_kind": "function_generation",
        "model": "recorded",
        "study": "study-1",
        "paired_cases": 4,
        **other,
    }
    return f"paired:{key['job_kind']}#{json.dumps(key)}"


def _study(
    rate: float, piece: ModelSuppliedPiece = _HINT, **other: Any
) -> ModelStoredPieceScore:
    return _score(
        piece.factor,
        piece.source_artifact,
        piece.source_commit,
        rate,
        _keyed_scope(piece, **other),
    )


def _hint_score(rate: float, scope: str = "") -> ModelStoredPieceScore:
    return _score(
        _HINT.factor,
        _HINT.source_artifact,
        _HINT.source_commit,
        rate,
        scope or _keyed_scope(_HINT),
    )


@pytest.mark.parametrize(
    ("scores", "sent"),
    [
        ((), True),
        ((_hint_score(1.0),), True),
        ((_hint_score(0.625),), True),
        ((_hint_score(0.5),), True),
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


def _rule(rule_id: str, content: str) -> ModelSuppliedPiece:
    return _HINT.model_copy(update={"content": content, "piece_id": rule_id})


_RULE_A = _rule("rule-a", "Rule A: round halves to the even number.")
_RULE_B = _rule("rule-b", "Rule B: never round an amount.")


def test_unhelpful_piece_is_left_out_by_its_own_score_not_a_neighbours() -> None:
    """Two rules of one file at one commit with opposite scores."""
    offered = (_RULE_A, _RULE_B)
    for scores in (
        (_study(1.0, _RULE_A), _study(0.0, _RULE_B)),
        (_study(0.0, _RULE_B), _study(1.0, _RULE_A)),
    ):
        handler_function_generation_orchestrator.RUNS.clear()
        prompt, _ = _first_prompt(*scores, offered=offered)
        assert (_RULE_A.content in prompt, _RULE_B.content in prompt) == (True, False)


@pytest.mark.parametrize(
    "score",
    [
        # The same rule at an older content.
        _study(0.0, content_revision=pieces.content_hash("the older text")),
        _study(0.0, job_kind="code_review"),
        _study(0.0, model="another-model"),
        _study(0.0, piece_id="another-rule"),
        # A row written before the key had these parts.
        _hint_score(0.0, "paired:function_generation"),
    ],
    ids=["older-content", "job-kind", "model", "piece-id", "old-row"],
)
def test_unhelpful_piece_is_left_out_only_by_a_score_of_the_same_key(
    score: ModelStoredPieceScore,
) -> None:
    prompt, _ = _first_prompt(score)
    assert _HINT.content in prompt


def test_unhelpful_piece_is_left_out_of_no_run_that_names_no_model() -> None:
    prompt, _ = _first_prompt(_study(0.0), model="")
    assert _HINT.content in prompt


@pytest.mark.parametrize(
    ("scores", "min_cases", "sent"),
    [
        # Two studies that disagree, in both orders: unclear, not the first row.
        ((_study(1.0), _study(0.25, study="study-2")), 4, True),
        ((_study(0.25), _study(1.0, study="study-2")), 4, True),
        # A tie beside a hurting study is a disagreement.
        ((_study(0.5), _study(0.25, study="study-2")), 4, True),
        # One pair of runs is too few cases to tell.
        ((_study(0.0, paired_cases=1),), 2, True),
        ((_study(0.0, paired_cases=2),), 2, False),
        # The amount of evidence that is enough is unread: nothing is left out.
        ((_study(0.0, paired_cases=400),), None, True),
        # A study with too few cases does not overrule one with enough.
        ((_study(1.0, paired_cases=1), _study(0.0, study="study-2")), 2, False),
    ],
)
def test_unhelpful_piece_is_left_out_only_on_enough_agreeing_evidence(
    scores: tuple[ModelStoredPieceScore, ...], min_cases: int | None, sent: bool
) -> None:
    prompt, _ = _first_prompt(*scores, min_paired_cases=min_cases)
    assert (_HINT.content in prompt) is sent


def test_unhelpful_piece_is_left_out_as_one_of_three_different_states() -> None:
    def state(*scores: ModelStoredPieceScore) -> tuple[float | None, str]:
        rows = pieces.candidates(
            SOURCE, (_HINT,), scores, model="recorded", min_paired_cases=4
        )
        (row,) = [r for r in rows if r.source == f"{_HINT_HASH}@{_HINT_HASH}"]
        rule = row.scope_rule_ref.rule_id if row.scope_rule_ref else ""
        return row.measured_lift, rule

    assert state() == (None, "unmeasured_is_sent")
    assert state(_study(0.0, paired_cases=1)) == (None, "unclear_is_sent")
    assert state(_study(0.25)) == (-0.5, "")


def test_unhelpful_piece_is_left_out_and_its_checks_are_still_run() -> None:
    """A rule left out of the question is still checked: the contract's checks judge the answer."""

    def run(*scores: ModelStoredPieceScore) -> tuple[list[Any], list[Any]]:
        handler_function_generation_orchestrator.RUNS.clear()
        sent = _drive(
            _request(
                optional_pieces=(_RULE_A,), stored_scores=scores, model="recorded"
            ),
            wrong=("line_total",),
        )
        checks = [
            (m.item, m.check_ids, m.test_source) for m in _of(sent, ModelTestRunRequest)
        ]
        return sent, checks

    with_rule, checked = run()
    assert any(
        _RULE_A.content in r.prompt for r in _of(with_rule, ModelDelegationRequest)
    )
    sent, checked_without_rule = run(_study(0.0, _RULE_A))
    assert not any(
        _RULE_A.content in r.prompt for r in _of(sent, ModelDelegationRequest)
    )
    assert checked_without_rule == checked
    (end,) = _of(sent, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.STUCK


def _trial_row(
    piece: ModelSuppliedPiece, *, run: int = 1, model: str = "recorded", **how: Any
) -> dict[str, object]:
    handler_function_generation_orchestrator.RUNS.clear()
    request = _request(
        correlation_id=UUID(int=run),
        optional_pieces=(piece,),
        trial_piece=pieces.content_hash(piece.content),
    )
    (row,) = _of(_drive(request, model=model, **how), ModelScoredRuntimeRow)
    (stored,) = _stored([row])
    return stored


def _read(stored: dict[str, object]) -> ModelStoredPieceScore:
    return ModelStoredPieceScore.model_validate(
        {name: stored[name] for name in ModelStoredPieceScore.model_fields}
    )


def test_only_a_paired_trial_claims_one_row_for_each_key() -> None:
    """Another rule, another study and another model are each another row; a replay is the same one."""
    twin = _rule("rule-twin", _RULE_A.content)
    base = _trial_row(_RULE_A)["capsule_hash"]
    assert _trial_row(_RULE_A)["capsule_hash"] == base
    others = [
        _trial_row(twin)["capsule_hash"],
        _trial_row(_RULE_A, run=2)["capsule_hash"],
        _trial_row(_RULE_A, model="another-model")["capsule_hash"],
    ]
    assert len({base, *others}) == 4


@pytest.mark.parametrize(
    ("needs", "model", "sent"),
    [
        ({"hurt_by_hint": ("line_total",)}, "recorded", False),
        ({}, "recorded", True),
        ({"needs_hint": ("line_total",)}, "recorded", True),
        ({"hurt_by_hint": ("line_total",)}, "another-model", True),
    ],
)
def test_unhelpful_piece_is_left_out_after_the_stored_trial_is_read_back(
    needs: dict[str, Any], model: str, sent: bool
) -> None:
    stored = _trial_row(_RULE_A, **needs)
    handler_function_generation_orchestrator.RUNS.clear()
    prompt, _ = _first_prompt(_read(stored), offered=(_RULE_A,), model=model)
    assert (_RULE_A.content in prompt) is sent


def test_only_a_paired_trial_claims_an_old_row_keeps_its_capsule_key() -> None:
    row = ModelScoredRuntimeRow.model_validate(
        {
            "factor": "adrs",
            "content": "text",
            "source_artifact": "docs/hint.md",
            "source_commit": "c1",
            "validity_scope": "paired:function_generation",
            "final_success_rate": 1.0,
            "first_pass_rate": 1.0,
            "cost_per_success_usd": 0.0,
            "proof_class": "runtime-observed-only",
            "attribution_class": "controlled_intervention",
            "routing_source": "delegation:m",
            "event_timestamp": "2026-01-01T00:00:00+00:00",
        }
    )
    old_key = (
        '{"content":"text","factor":"adrs","schema_version":"v1",'
        '"source_artifact":"docs/hint.md","source_commit":"c1"}'
    )
    (stored,) = _stored([row])
    assert stored["capsule_hash"] == hashlib.sha256(old_key.encode()).hexdigest()
    assert stored["validity_scope"] == "paired:function_generation"


@pytest.mark.parametrize(
    ("studies", "min_cases", "expected"),
    [
        ([], 4, ("unmeasured", None)),
        ([], None, ("unmeasured", None)),
        ([(0.0, 400)], None, ("unclear", None)),
        ([(1.0, 4)], 4, ("helps", 1.0)),
        ([(0.5, 4)], 4, ("tie", 0.5)),
        ([(0.5, 4), (0.5, 8)], 4, ("tie", 0.5)),
        ([(0.25, 5)], 4, ("hurts", 0.25)),
        ([(0.0, 3)], 4, ("unclear", None)),
        ([(1.0, 4), (0.75, 4)], 4, ("helps", 0.875)),
        ([(0.5, 4), (0.25, 4)], 4, ("unclear", None)),
        ([(0.25, 4), (0.0, 4)], 4, ("hurts", 0.125)),
        ([(1.0, 4), (0.25, 4)], 4, ("unclear", None)),
        ([(0.25, 4), (1.0, 4)], 4, ("unclear", None)),
        ([(1.0, 1), (0.0, 4)], 4, ("hurts", 0.0)),
        # A small spread across the line between help and no help is a disagreement.
        ([(0.75, 4), (0.5, 4)], 4, ("unclear", None)),
        # The mean is of the studies, however many cases each holds.
        ([(1.0, 4), (0.75, 12)], 4, ("helps", 0.875)),
    ],
)
def test_unhelpful_piece_is_left_out_by_the_state_of_the_studies(
    studies: list[tuple[float, int]],
    min_cases: int | None,
    expected: tuple[str, float | None],
) -> None:
    assert measured_state(studies, min_cases) == expected


def test_unhelpful_piece_is_left_out_of_one_arm_of_a_trial_named_by_rule_id() -> None:
    sent = _drive(_request(optional_pieces=(_RULE_A,), trial_piece="rule-a"))
    asked = [_RULE_A.content in r.prompt for r in _of(sent, ModelDelegationRequest)]
    assert (asked.count(True), asked.count(False)) == (_FUNCTIONS, _FUNCTIONS)
    (row,) = _of(sent, ModelScoredRuntimeRow)
    assert row.evidence is not None
    assert (row.evidence.piece_id, row.evidence.paired_cases) == ("rule-a", 4)
    assert row.evidence.content_revision == pieces.content_hash(_RULE_A.content)
    assert (row.evidence.job_kind, row.evidence.model) == (
        "function_generation",
        "recorded",
    )


def _refused(sent: list[Any]) -> str:
    """The reason of a run that was refused before any model call."""
    assert not _of(sent, ModelDelegationRequest)
    (end,) = _of(sent, ModelGenerationEnded)
    assert end.outcome is EnumRunOutcome.REFUSED
    return end.error


@pytest.mark.parametrize("reverse", [False, True])
def test_every_piece_is_named_once_so_a_duplicate_id_is_refused(reverse: bool) -> None:
    """Two texts under one id: a score or a trial could not say which one it means."""
    offered = (
        _rule("rule-x", "Rule A: round halves to the even number."),
        _rule("rule-x", "Rule B: never round an amount."),
    )
    offered = offered[::-1] if reverse else offered
    assert "'rule-x'" in _refused(_drive(_request(optional_pieces=offered)))


def test_every_piece_is_named_once_so_a_repeated_text_is_refused() -> None:
    """Without an id the content hash is the name; the fixed example holds one already."""
    assert _HINT_HASH in _refused(_drive(_request(optional_pieces=(_HINT, _HINT))))
    handler_function_generation_orchestrator.RUNS.clear()
    example = _HINT.model_copy(update={"content": render.EXEMPLAR})
    error = _refused(_drive(_request(optional_pieces=(example,))))
    assert pieces.content_hash(render.EXEMPLAR) in error


@pytest.mark.parametrize("piece_id", ["required:invariants", "required:new_kind"])
def test_every_piece_is_named_apart_from_the_required_ids(piece_id: str) -> None:
    """A trial of an optional piece under a required id would take the requirements out."""
    offered = (_rule(piece_id, "Optional text."),)
    sent = _drive(_request(optional_pieces=offered, trial_piece=piece_id))
    assert f"'{piece_id}'" in _refused(sent)


def test_every_piece_is_named_to_the_text_from_selection_to_question() -> None:
    """A selection made for one text of a rule does not send another text of it."""
    old, new = _rule("rule-x", "The older text."), _rule("rule-x", "The newer text.")
    chosen = pieces.candidates(SOURCE, (old,), (), model="recorded", min_paired_cases=4)
    selected = frozenset(row.source for row in chosen)
    assert old.content in pieces.question(SOURCE, (old,), (), selected)[0]
    assert new.content not in pieces.question(SOURCE, (new,), (), selected)[0]


@pytest.mark.parametrize("named", ["shared-content", "id-is-a-hash"])
def test_only_a_paired_trial_claims_for_exactly_one_piece(named: str) -> None:
    """A trial name that fits two pieces is refused, never the first of them."""
    if named == "shared-content":
        offered = (_rule("rule-a", "Same text."), _rule("rule-b", "Same text."))
        trial_piece = pieces.content_hash("Same text.")
    else:
        other = _rule("rule-b", "The other text.")
        trial_piece = pieces.content_hash(other.content)
        offered = (_rule(trial_piece, "First text."), other)
    sent = _drive(_request(optional_pieces=offered, trial_piece=trial_piece))
    assert "more than one" in _refused(sent)


@pytest.mark.parametrize(
    ("scores", "sent"),
    [
        # One study holding two different rows says nothing, in either order.
        ((_study(0.0), _study(0.25)), True),
        ((_study(0.25), _study(0.0)), True),
        ((_study(0.0), _study(1.0)), True),
        ((_study(0.0), _study(0.0, paired_cases=8)), True),
        # A replayed row is one study, and it still counts.
        ((_study(0.0), _study(0.0)), False),
        # Another study that was not contradicted still counts.
        ((_study(0.0), _study(1.0), _study(0.0, study="study-2")), False),
    ],
    ids=["both-hurt", "both-hurt-reversed", "opposite", "cases", "replay", "other"],
)
def test_unhelpful_piece_is_left_out_by_no_study_that_contradicts_itself(
    scores: tuple[ModelStoredPieceScore, ...], sent: bool
) -> None:
    prompt, _ = _first_prompt(*scores)
    assert (_HINT.content in prompt) is sent


def test_unhelpful_piece_is_left_out_by_the_policy_only_below_no_lift() -> None:
    def kept(lift: float) -> bool:
        row = ModelContextCandidate(
            factor=EnumContextFactor.ADRS,
            source="piece",
            is_required=False,
            effectiveness_score=0.5,
            measured_lift=lift,
        )
        answer = HandlerContextSelectionPolicy().handle(
            ModelContextSelectionRequest(candidates=(row,))
        )
        return bool(answer.selections)

    assert [kept(x) for x in (-0.01, 0.0, 0.01)] == [False, True, True]
