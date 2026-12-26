# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which pieces a question holds: their names, the policy's candidates and the package hash (OMN-13651)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from omnibase_core.enums.enum_context_factor import EnumContextFactor

from omnimarket.events.capsule_feedback import ModelPairedEvidence
from omnimarket.models.context_selection.model_selection_request import (
    ModelContextCandidate,
)
from omnimarket.models.context_selection.model_selection_rule_ref import (
    ModelSelectionRuleRef,
)
from omnimarket.models.function_generation import (
    PAIRED_SCOPE_PREFIX,
    ModelContextPiece,
    ModelPieceSource,
    ModelStoredPieceScore,
    ModelSuppliedPiece,
)
from omnimarket.nodes.node_function_generation_reducer.handlers import render
from omnimarket.nodes.node_function_generation_reducer.handlers.decisions import (
    identity_refusal,
    known_studies,
    measured_state,
)

# The kind of job this loop is; a score of another kind says nothing here.
JOB_KIND = "function_generation"

# The kinds a question cannot do without: requirements, types, present code and failing tests.
REQUIRED_FACTORS = (
    EnumContextFactor.INVARIANTS,
    EnumContextFactor.CANONICAL_SHAPES,
    EnumContextFactor.REPO_STATE,
    EnumContextFactor.LOCAL_FAILURES,
)
# Ids under this prefix name the required pieces; no optional piece may take one.
_REQUIRED_PREFIX = "required:"
_UNMEASURED = ModelSelectionRuleRef(profile_id=JOB_KIND, rule_id="unmeasured_is_sent")
_UNCLEAR = ModelSelectionRuleRef(profile_id=JOB_KIND, rule_id="unclear_is_sent")


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def package_hash(pieces: Sequence[ModelContextPiece]) -> str:
    """The hash of the whole package. The order counts: another order is another question."""
    rows = [p.model_dump(mode="json") for p in pieces]
    return content_hash(json.dumps(rows, sort_keys=True))


def required_id(factor: EnumContextFactor) -> str:
    return f"{_REQUIRED_PREFIX}{factor.value}"


def offered(supplied: Sequence[ModelSuppliedPiece]) -> list[ModelSuppliedPiece]:
    """The optional pieces of a run: the fixed example, then what the caller offers."""
    artifact, commit = render.EXEMPLAR_SOURCE
    fixed = ModelSuppliedPiece(
        factor=EnumContextFactor.EXEMPLAR,
        content=render.EXEMPLAR,
        source_artifact=artifact,
        source_commit=commit,
    )
    return [fixed, *supplied]


def without_source(
    source: ModelPieceSource | None, supplied: Sequence[ModelSuppliedPiece]
) -> str:
    """Why the run is refused, or an empty text."""
    if source is None or not (source.source_artifact and source.source_commit):
        return "the contract has no source file and commit"
    for piece in supplied:
        if not (piece.source_artifact and piece.source_commit):
            return f"a {piece.factor.value} piece has no source file and commit"
    return ""


def stable_id(piece: ModelSuppliedPiece) -> str:
    return piece.piece_id or content_hash(piece.content)


def selection_id(piece: ModelSuppliedPiece) -> str:
    """The piece at this content: what the policy selects and the question renders."""
    return f"{stable_id(piece)}@{content_hash(piece.content)}"


def refused_identity(supplied: Sequence[ModelSuppliedPiece], trial_piece: str) -> str:
    """Why the pieces or the trial name do not name one piece each, or an empty text."""
    named = [(stable_id(p), content_hash(p.content)) for p in offered(supplied)]
    return identity_refusal(named, trial_piece, _REQUIRED_PREFIX)


def on_trial(
    supplied: Sequence[ModelSuppliedPiece], trial_piece: str
) -> ModelSuppliedPiece | None:
    """The one optional piece a trial names, by its id or its content hash; else None."""
    named = [
        p
        for p in offered(supplied)
        if trial_piece in (stable_id(p), content_hash(p.content))
    ]
    return named[0] if len(named) == 1 else None


def _studies(
    scores: Sequence[ModelStoredPieceScore], piece: ModelSuppliedPiece, model: str
) -> list[tuple[str, float, int]]:
    """The stored rows of this piece at this content, on this kind of job and model, with their study."""
    wanted = (stable_id(piece), content_hash(piece.content), JOB_KIND, model)
    found: list[tuple[str, float, int]] = []
    for row in scores:
        evidence = ModelPairedEvidence.from_stored_scope(row.validity_scope)
        # A plain success rate, or a row without the parts of the key, scores nothing.
        if evidence is None or not row.validity_scope.startswith(PAIRED_SCOPE_PREFIX):
            continue
        key = (
            evidence.piece_id,
            evidence.content_revision,
            evidence.job_kind,
            evidence.model,
        )
        if row.factor == piece.factor and key == wanted:
            found.append((evidence.study, row.success_rate, evidence.paired_cases))
    return found


def candidates(
    source: ModelPieceSource,
    supplied: Sequence[ModelSuppliedPiece],
    scores: Sequence[ModelStoredPieceScore],
    *,
    model: str,
    min_paired_cases: int | None,
) -> tuple[ModelContextCandidate, ...]:
    """What the policy is offered. Only a piece measured as harmful carries a lift that leaves it out."""
    rows: list[ModelContextCandidate] = [
        ModelContextCandidate(
            factor=factor, source=required_id(factor), is_required=True
        )
        for factor in REQUIRED_FACTORS
    ]
    for piece in offered(supplied):
        rows_of_piece = _studies(scores, piece, model)
        studies = known_studies(rows_of_piece)
        state, score = measured_state(studies, min_paired_cases)
        if rows_of_piece and not studies:
            state = "unclear"
        rule = {"unmeasured": _UNMEASURED, "unclear": _UNCLEAR}.get(state)
        rows.append(
            ModelContextCandidate(
                factor=piece.factor,
                source=selection_id(piece),
                is_required=False,
                effectiveness_score=score,
                measured_lift=None if score is None else 2 * score - 1,
                scope_rule_ref=rule,
            )
        )
    return tuple(rows)


def question(
    source: ModelPieceSource,
    supplied: Sequence[ModelSuppliedPiece],
    fixed: Sequence[tuple[EnumContextFactor, str]],
    selected: frozenset[str],
) -> tuple[str, tuple[ModelContextPiece, ...]]:
    """The text to send and the name of each piece in it: the selected optional pieces lead."""
    texts: list[str] = []
    named: list[ModelContextPiece] = []
    rows: list[tuple[EnumContextFactor, str, ModelPieceSource, str]] = [
        (p.factor, p.content, p, selection_id(p)) for p in offered(supplied)
    ]
    rows += [(f, text, source, required_id(f)) for f, text in fixed]
    for factor, text, origin, wanted in rows:
        if wanted not in selected:
            continue
        texts.append(text)
        named.append(
            ModelContextPiece(
                factor=factor,
                content_hash=content_hash(text),
                source_artifact=origin.source_artifact,
                source_commit=origin.source_commit,
            )
        )
    return "\n".join(texts), tuple(named)


__all__ = [
    "JOB_KIND",
    "REQUIRED_FACTORS",
    "candidates",
    "content_hash",
    "offered",
    "on_trial",
    "package_hash",
    "question",
    "refused_identity",
    "required_id",
    "selection_id",
    "stable_id",
    "without_source",
]
