# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pass rule of one generated handler-exercise dispatch (OMN-26337).

A dispatch passes only with a typed output or a typed error, inside the event's deadline, with
no orphaned dispatch. A dispatch that never returns fails, whether it is reported as unanswered
or not reported at all.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_handler_exercise_verdict_compute.handlers.handler_handler_exercise_verdict import (
    HandlerHandlerExerciseVerdict,
)
from omnimarket.nodes.node_handler_exercise_verdict_compute.models.model_handler_exercise_verdict import (
    EnumDispatchAnswer,
    EnumDispatchFailure,
    ModelDispatchObservation,
    ModelExpectedDispatch,
    ModelHandlerExerciseVerdictRequest,
    ModelHandlerExerciseVerdictResult,
)

pytestmark = pytest.mark.unit

DEADLINE_MS = 1000


def _expected(event_id: str) -> ModelExpectedDispatch:
    return ModelExpectedDispatch(event_id=event_id, deadline_ms=DEADLINE_MS)


def _observed(
    event_id: str,
    answer: EnumDispatchAnswer = EnumDispatchAnswer.TYPED_OUTPUT,
    elapsed_ms: int | None = 10,
    orphaned: bool = False,
) -> ModelDispatchObservation:
    return ModelDispatchObservation(
        event_id=event_id, answer=answer, elapsed_ms=elapsed_ms, orphaned=orphaned
    )


def _judge(
    expected: tuple[ModelExpectedDispatch, ...],
    observed: tuple[ModelDispatchObservation, ...],
) -> ModelHandlerExerciseVerdictResult:
    return HandlerHandlerExerciseVerdict().handle(
        ModelHandlerExerciseVerdictRequest(expected=expected, observed=observed)
    )


@pytest.mark.parametrize(
    "answer", [EnumDispatchAnswer.TYPED_OUTPUT, EnumDispatchAnswer.TYPED_ERROR]
)
def test_handler_exercise_pass_rule_passes_a_typed_answer_at_the_deadline(
    answer: EnumDispatchAnswer,
) -> None:
    result = _judge((_expected("a"),), (_observed("a", answer, DEADLINE_MS),))
    assert result.passed
    assert result.verdicts[0].failures == ()


@pytest.mark.parametrize(
    "observed",
    [
        (),
        (_observed("a", EnumDispatchAnswer.NO_ANSWER, None),),
    ],
    ids=["not-reported", "reported-unanswered"],
)
def test_handler_exercise_pass_rule_fails_a_dispatch_that_never_returns(
    observed: tuple[ModelDispatchObservation, ...],
) -> None:
    result = _judge((_expected("a"), _expected("b")), (*observed, _observed("b")))
    assert not result.passed
    verdicts = {v.event_id: v for v in result.verdicts}
    assert verdicts["a"].failures == (EnumDispatchFailure.NEVER_RETURNED,)
    assert verdicts["b"].passed


@pytest.mark.parametrize(
    ("observation", "failure"),
    [
        (
            _observed("a", EnumDispatchAnswer.UNTYPED_ERROR),
            EnumDispatchFailure.UNTYPED_ERROR,
        ),
        (
            _observed("a", elapsed_ms=DEADLINE_MS + 1),
            EnumDispatchFailure.DEADLINE_MISSED,
        ),
        (_observed("a", elapsed_ms=None), EnumDispatchFailure.DEADLINE_MISSED),
        (_observed("a", orphaned=True), EnumDispatchFailure.ORPHANED_DISPATCH),
    ],
    ids=["untyped", "late", "untimed", "orphaned"],
)
def test_handler_exercise_pass_rule_names_each_failure(
    observation: ModelDispatchObservation, failure: EnumDispatchFailure
) -> None:
    result = _judge((_expected("a"),), (observation,))
    assert not result.passed
    assert result.verdicts[0].failures == (failure,)


def test_handler_exercise_pass_rule_does_not_pass_an_empty_run() -> None:
    assert not _judge((), ()).passed


@pytest.mark.parametrize(
    ("expected", "observed"),
    [
        ((_expected("a"), _expected("a")), ()),
        ((_expected("a"),), (_observed("a"), _observed("a"))),
        ((_expected("a"),), (_observed("other"),)),
    ],
    ids=["expected-twice", "observed-twice", "observed-unknown"],
)
def test_handler_exercise_pass_rule_refuses_an_ambiguous_run(
    expected: tuple[ModelExpectedDispatch, ...],
    observed: tuple[ModelDispatchObservation, ...],
) -> None:
    with pytest.raises(ValidationError):
        _judge(expected, observed)


def test_handler_exercise_pass_rule_requires_the_orphan_reading() -> None:
    with pytest.raises(ValidationError):
        ModelDispatchObservation.model_validate(
            {"event_id": "a", "answer": "typed-output", "elapsed_ms": 1}
        )


def test_handler_exercise_pass_rule_requires_the_elapsed_reading() -> None:
    with pytest.raises(ValidationError):
        ModelDispatchObservation.model_validate(
            {"event_id": "a", "answer": "typed-output", "orphaned": False}
        )


def test_handler_exercise_pass_rule_lists_both_failures_for_an_orphaned_unanswered_dispatch() -> (
    None
):
    result = _judge(
        (_expected("a"),),
        (_observed("a", EnumDispatchAnswer.NO_ANSWER, None, orphaned=True),),
    )
    assert not result.passed
    assert result.verdicts[0].failures == (
        EnumDispatchFailure.NEVER_RETURNED,
        EnumDispatchFailure.ORPHANED_DISPATCH,
    )


def test_handler_exercise_pass_rule_refuses_a_negative_elapsed_ms() -> None:
    with pytest.raises(ValidationError):
        _observed("a", elapsed_ms=-1)


@pytest.mark.parametrize("deadline_ms", [0, -1])
def test_handler_exercise_pass_rule_refuses_a_non_positive_deadline(
    deadline_ms: int,
) -> None:
    with pytest.raises(ValidationError):
        ModelExpectedDispatch(event_id="a", deadline_ms=deadline_ms)
