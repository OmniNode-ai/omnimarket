# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""score_judgements: score lab answers to "does this test show this requirement" by fixed rules.

Exemplar: ``_engine_score`` of ``handler_classify_eval.py`` (one row per engine, failures typed). A call
whose receipt differs from what was asked, a failed call and an unreadable call cast no vote and are
counted by cause; a row with no vote is never a pass. The bar is injected: no value of it stands here.
No clock, no model call, no I/O.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass

from omnimarket.handlers.stats_wilson import wilson_interval
from omnimarket.models.eval_classify.model_classify_eval import ModelClassifyEvalRequest
from omnimarket.models.eval_classify.model_judgement_eval import (
    EnumJudgementAnswer,
    EnumJudgementLabel,
    EnumJudgementNoVote,
    EnumJudgementRowKind,
    EnumJudgementVerdict,
    ModelJudgementArm,
    ModelJudgementArmScore,
    ModelJudgementCall,
    ModelJudgementCauseCount,
    ModelJudgementPair,
    ModelJudgementRow,
    ModelJudgementScore,
)
from omnimarket.models.eval_classify.model_judgement_trial_bar import (
    ModelJudgementTrialBar,
)


@dataclass(frozen=True)
class _Outcome:
    """What one arm, or one pair, says of one row."""

    voted: bool
    accepted: bool
    cannot_tell: bool
    line_not_found: bool
    served_model: str | None
    seconds: float | None
    causes: Counter[str]
    repeats: int
    has_record: bool


def _normalise(line: str) -> str:
    """Strip, and count a run of spaces as one."""
    return " ".join(part for part in line.strip().split(" ") if part)


def _line_shown(line: str | None, test_code: str) -> bool:
    wanted = _normalise(line or "")
    return bool(wanted) and any(
        wanted == _normalise(shown) for shown in test_code.splitlines()
    )


def _no_vote_cause(call: ModelJudgementCall, arm: ModelJudgementArm) -> str | None:
    """Why the call casts no vote, or None when it casts one."""
    if call.requested_backend not in (None, arm.backend):
        return EnumJudgementNoVote.OTHER_BACKEND_REQUESTED.value
    if call.answering_backend not in (None, arm.backend):
        return EnumJudgementNoVote.OTHER_BACKEND_ANSWERED.value
    if call.served_model not in (None, arm.served_model):
        return EnumJudgementNoVote.OTHER_SERVED_MODEL.value
    if call.failure_cause is not None:
        return call.failure_cause
    if call.exit_code not in (None, 0):
        return EnumJudgementNoVote.FAILED_WITHOUT_CAUSE.value
    if call.pin_honoured is not True:
        return EnumJudgementNoVote.PIN_NOT_HONOURED.value
    receipt = (
        call.requested_backend,
        call.answering_backend,
        call.served_model,
        call.exit_code,
        call.answer,
    )
    if any(value is None for value in receipt):
        return EnumJudgementNoVote.UNREADABLE.value
    return None


def _arm_outcome(
    row: ModelJudgementRow,
    calls: list[ModelJudgementCall],
    arm: ModelJudgementArm,
) -> _Outcome:
    """The first call with a vote counts; every call without one is counted by its cause."""
    causes: Counter[str] = Counter()
    counted: ModelJudgementCall | None = None
    for call in calls:
        cause = _no_vote_cause(call, arm)
        if cause is not None:
            causes[cause] += 1
        elif counted is None:
            counted = call
    if not calls:
        causes[EnumJudgementNoVote.MISSING.value] += 1
    said_yes = counted is not None and counted.answer is EnumJudgementAnswer.YES
    shown = counted is not None and _line_shown(counted.line, row.test_code)
    return _Outcome(
        voted=counted is not None,
        accepted=said_yes and shown,
        cannot_tell=counted is not None
        and counted.answer is EnumJudgementAnswer.CANNOT_TELL,
        line_not_found=said_yes and not shown,
        served_model=counted.served_model if counted else None,
        seconds=counted.seconds if counted else None,
        causes=causes,
        repeats=max(len(calls) - 1, 0),
        has_record=bool(calls),
    )


def _pair_outcome(first: _Outcome, second: _Outcome) -> _Outcome:
    """Both must say yes, and two answers of one served model are not two votes."""
    both = first.voted and second.voted
    same_model = both and first.served_model == second.served_model
    voted = both and not same_model
    causes = first.causes + second.causes
    if same_model:
        causes[EnumJudgementNoVote.SAME_SERVED_MODEL.value] += 1
    seconds = None
    if voted and first.seconds is not None and second.seconds is not None:
        seconds = first.seconds + second.seconds
    return _Outcome(
        voted=voted,
        accepted=voted and first.accepted and second.accepted,
        cannot_tell=voted and (first.cannot_tell or second.cannot_tell),
        line_not_found=voted and (first.line_not_found or second.line_not_found),
        served_model=None,
        seconds=seconds,
        causes=causes,
        repeats=first.repeats + second.repeats,
        has_record=first.has_record and second.has_record,
    )


def score_judgements(
    request: ModelClassifyEvalRequest, bar: ModelJudgementTrialBar
) -> ModelJudgementScore:
    """The request is already checked: ids are unique and every call names a known row and arm."""
    assert request.arms is not None
    calls: dict[tuple[str, str], list[ModelJudgementCall]] = {}
    for call in request.calls:
        calls.setdefault((call.arm, call.row_id), []).append(call)
    outcomes = {
        arm.backend: {
            row.id: _arm_outcome(row, calls.get((arm.backend, row.id), []), arm)
            for row in request.rows
        }
        for arm in request.arms.backends
    }
    return ModelJudgementScore(
        arms=tuple(
            _score((arm.backend,), request.rows, outcomes[arm.backend], bar)
            for arm in request.arms.backends
        ),
        pairs=tuple(
            _score_pair(pair, request.rows, outcomes, bar)
            for pair in request.arms.pairs
        ),
    )


def _score_pair(
    pair: ModelJudgementPair,
    rows: tuple[ModelJudgementRow, ...],
    outcomes: Mapping[str, Mapping[str, _Outcome]],
    bar: ModelJudgementTrialBar,
) -> ModelJudgementArmScore:
    both = {
        row.id: _pair_outcome(
            outcomes[pair.first][row.id], outcomes[pair.second][row.id]
        )
        for row in rows
    }
    return _score((pair.first, pair.second), rows, both, bar)


def _score(
    backends: tuple[str, ...],
    rows: tuple[ModelJudgementRow, ...],
    outcomes: Mapping[str, _Outcome],
    bar: ModelJudgementTrialBar,
) -> ModelJudgementArmScore:
    wrong = [row for row in rows if row.label is EnumJudgementLabel.NO]
    right = [row for row in rows if row.label is EnumJudgementLabel.YES]
    accepted_by_kind = Counter(row.kind for row in wrong if outcomes[row.id].accepted)
    wrong_accepted = sum(accepted_by_kind.values())
    upper_bound = wilson_interval(wrong_accepted, len(wrong))[1]
    right_not_accepted = sum(not outcomes[row.id].accepted for row in right)
    ordered = [outcomes[row.id] for row in rows]
    causes: Counter[str] = Counter()
    for outcome in ordered:
        causes.update(outcome.causes)
    without_vote = sum(not outcome.voted for outcome in ordered)
    no_vote_share = without_vote / len(rows)
    seconds = sorted(
        outcome.seconds for outcome in ordered if outcome.seconds is not None
    )
    natural = accepted_by_kind[EnumJudgementRowKind.NATURAL]

    if no_vote_share > bar.max_no_vote_share or not wrong or not right:
        verdict = EnumJudgementVerdict.NO_RESULT
    elif (
        upper_bound <= bar.max_wrong_accept_upper_bound
        and natural <= bar.max_refused_pairs_accepted
        and right_not_accepted / len(right) <= bar.max_right_not_accepted
    ):
        verdict = EnumJudgementVerdict.PASS
    else:
        verdict = EnumJudgementVerdict.FAIL

    return ModelJudgementArmScore(
        backends=backends,
        verdict=verdict,
        rows=len(rows),
        wrong_rows=len(wrong),
        wrong_accepted=wrong_accepted,
        wrong_accept_upper_bound=upper_bound,
        wrong_accepted_signed=accepted_by_kind[EnumJudgementRowKind.SIGNED],
        wrong_accepted_natural=natural,
        wrong_accepted_built=accepted_by_kind[EnumJudgementRowKind.BUILT],
        right_rows=len(right),
        right_not_accepted=right_not_accepted,
        cannot_tell=sum(outcome.cannot_tell for outcome in ordered),
        yes_line_not_found=sum(outcome.line_not_found for outcome in ordered),
        rows_without_vote=without_vote,
        no_vote_share=no_vote_share,
        no_vote_by_cause=tuple(
            ModelJudgementCauseCount(cause=cause, count=count)
            for cause, count in sorted(causes.items())
        ),
        repeats=sum(outcome.repeats for outcome in ordered),
        rows_without_record=tuple(
            row.id for row in rows if not outcomes[row.id].has_record
        ),
        median_seconds=statistics.median(seconds) if seconds else None,
        # nearest rank: the time the slowest tenth of the judgements reach
        slowest_tenth_seconds=seconds[math.ceil(0.9 * len(seconds)) - 1]
        if seconds
        else None,
    )
