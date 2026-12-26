# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which pieces a question holds: their names, the policy's candidates and the package hash (OMN-13651)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

from omnibase_core.enums.enum_context_factor import EnumContextFactor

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

# The kinds a question cannot do without: requirements, types, present code and failing tests.
REQUIRED_FACTORS = (
    EnumContextFactor.INVARIANTS,
    EnumContextFactor.CANONICAL_SHAPES,
    EnumContextFactor.REPO_STATE,
    EnumContextFactor.LOCAL_FAILURES,
)
_UNMEASURED = ModelSelectionRuleRef(
    profile_id="function_generation", rule_id="unmeasured_is_sent"
)


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def package_hash(pieces: Sequence[ModelContextPiece]) -> str:
    """The hash of the whole package. The order counts: another order is another question."""
    rows = [p.model_dump(mode="json") for p in pieces]
    return content_hash(json.dumps(rows, sort_keys=True))


def required_id(factor: EnumContextFactor) -> str:
    return f"required:{factor.value}"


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


def _paired_score(
    scores: Sequence[ModelStoredPieceScore],
    factor: EnumContextFactor,
    source: ModelPieceSource,
) -> float | None:
    """The stored paired score of a piece. A plain success rate is no measure of help."""
    for row in scores:
        if (row.factor, row.source_artifact, row.source_commit) == (
            factor,
            source.source_artifact,
            source.source_commit,
        ) and row.validity_scope.startswith(PAIRED_SCOPE_PREFIX):
            return row.success_rate
    return None


def candidates(
    source: ModelPieceSource,
    supplied: Sequence[ModelSuppliedPiece],
    scores: Sequence[ModelStoredPieceScore],
) -> tuple[ModelContextCandidate, ...]:
    rows: list[ModelContextCandidate] = []
    for factor in REQUIRED_FACTORS:
        score = _paired_score(scores, factor, source)
        rows.append(
            ModelContextCandidate(
                factor=factor,
                source=required_id(factor),
                is_required=True,
                effectiveness_score=score,
                measured_lift=None if score is None else 2 * score - 1,
            )
        )
    for piece in offered(supplied):
        score = _paired_score(scores, piece.factor, piece)
        rows.append(
            ModelContextCandidate(
                factor=piece.factor,
                source=content_hash(piece.content),
                is_required=False,
                effectiveness_score=score,
                measured_lift=None if score is None else 2 * score - 1,
                scope_rule_ref=_UNMEASURED if score is None else None,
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
        (p.factor, p.content, p, content_hash(p.content)) for p in offered(supplied)
    ]
    rows += [(f, text, source, required_id(f)) for f, text in fixed]
    for factor, text, origin, selection_id in rows:
        if selection_id not in selected:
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
    "REQUIRED_FACTORS",
    "candidates",
    "content_hash",
    "offered",
    "package_hash",
    "question",
    "required_id",
    "without_source",
]
