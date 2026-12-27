# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Join class, original stop and truth to frozen answers and count them (OMN-28584)."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    EnumCheck,
    EnumColumn,
    EnumPhase,
    EnumSignal,
    EnumTruth,
    ModelAnswer,
    ModelCodeCount,
    ModelGroupCount,
    ModelJoinedRow,
    ModelScore,
    ModelScoredRow,
    ModelScoreRequest,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.observation import (
    RowSetError,
    answers_digest,
    match_manifest,
    match_rows,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.signal_table import (
    column_of,
)

_START = frozenset({EnumPhase.DISPATCH, EnumPhase.FIRST_RENDER})


def truth_for(row: ModelJoinedRow, check: EnumCheck, phase: EnumPhase) -> EnumTruth:
    """The entry of this phase, else for a start phase the entry with no phase."""
    named = [t for t in row.truth if t.check is check]
    for wanted in (phase, None):
        if wanted is None and phase not in _START:
            break
        values = [t.value for t in named if t.phase is wanted]
        if len(values) > 1:
            raise RowSetError(f"doubled truth: {row.row_id} {check.value}")
        if values:
            return values[0]
    return EnumTruth.UNKNOWN


def joined_by_id(rows: Sequence[ModelJoinedRow]) -> dict[str, ModelJoinedRow]:
    return {r.row_id: r for r in rows}


def signal_of(answer: ModelAnswer, truth_row: ModelJoinedRow) -> EnumSignal:
    """The frozen signal as it is: the joined class never changes it."""
    return answer.signal


def _check_answers(request: ModelScoreRequest) -> None:
    answers = request.answers.answers
    if answers_digest(answers) != request.answers.answers_sha256:
        raise RowSetError("answers differ from their frozen digest")
    digests = sorted({(a.row_id, a.input_digest) for a in answers})
    match_manifest(request.manifest, digests, "answers")
    seen = Counter((a.row_id, a.check, a.phase) for a in answers)
    for (row_id, check, _), count in seen.items():
        if count > 1:
            raise RowSetError(f"doubled answer: {row_id} {check.value}")
    for entry in request.manifest:
        have = {check for row_id, check, _ in seen if row_id == entry.row_id}
        if have != set(EnumCheck):
            raise RowSetError(f"answer missing for row: {entry.row_id}")


def score(request: ModelScoreRequest) -> ModelScore:
    _check_answers(request)
    match_rows(
        [e.row_id for e in request.manifest],
        [r.row_id for r in request.joined],
        "joined rows",
    )
    joined = joined_by_id(request.joined)
    rows: list[ModelScoredRow] = []
    groups: defaultdict[tuple[EnumCheck, str, EnumPhase], list[ModelAnswer]] = (
        defaultdict(list)
    )
    columns: defaultdict[tuple[EnumCheck, str, EnumPhase], Counter[EnumColumn]] = (
        defaultdict(Counter)
    )
    codes: defaultdict[tuple[EnumCheck, str, EnumPhase, str], list[str]] = defaultdict(
        list
    )
    for answer in request.answers.answers:
        truth_row = joined[answer.row_id]
        column = column_of(
            signal_of(answer, truth_row),
            truth_for(truth_row, answer.check, answer.phase),
        )
        key = (answer.check, truth_row.job_class, answer.phase)
        groups[key].append(answer)
        columns[key][column] += 1
        for code in answer.codes:
            codes[(*key, code)].append(answer.input_digest)
        rows.append(
            ModelScoredRow(
                row_id=answer.row_id,
                job_class=truth_row.job_class,
                check=answer.check,
                phase=answer.phase,
                column=column,
                codes=answer.codes,
                original_stop=truth_row.original_stop,
            )
        )
    return ModelScore(
        rows_total=len(request.manifest),
        distinct_inputs_total=len({e.input_digest for e in request.manifest}),
        groups=tuple(
            ModelGroupCount(
                check=key[0],
                job_class=key[1],
                phase=key[2],
                eligible=len(members),
                distinct_inputs=len({a.input_digest for a in members}),
                columns={c: columns[key][c] for c in EnumColumn},
                stopped_by=dict(
                    sorted(
                        Counter(
                            joined[a.row_id].original_stop or "none recorded"
                            for a in members
                        ).items()
                    )
                ),
            )
            for key, members in sorted(groups.items())
        ),
        codes=tuple(
            ModelCodeCount(
                check=check,
                job_class=job_class,
                phase=phase,
                code=code,
                rows=len(digests),
                distinct_inputs=len(set(digests)),
            )
            for (check, job_class, phase, code), digests in sorted(codes.items())
        ),
        rows=tuple(rows),
    )
