# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of the commit round verdict node."""

from __future__ import annotations

from ..models.model_commit_round_verdict import (
    ModelCommitRoundVerdictRequest,
    ModelCommitRoundVerdictResult,
)


class NodeCompute:
    """Base class of the generated node."""


class CommitRoundVerdict(NodeCompute):
    """Handler of the CommitRoundVerdict node."""

    def handle(
        self, request: ModelCommitRoundVerdictRequest
    ) -> ModelCommitRoundVerdictResult:
        return decide(request)


def decide(request: ModelCommitRoundVerdictRequest) -> ModelCommitRoundVerdictResult:
    rounds: list[list[str]] = request.rounds
    ceiling: int = request.ceiling
    if not rounds:
        return ModelCommitRoundVerdictResult(verdict="go_on", at=[], reason="no_round")
    last_round = set(rounds[-1])
    if not last_round:
        return ModelCommitRoundVerdictResult(
            verdict="passed", at=[], reason="all_passed"
        )
    if len(rounds) >= 2:
        prev_round = set(rounds[-2])
        repeated = sorted(last_round & prev_round)
        if repeated:
            return ModelCommitRoundVerdictResult(
                verdict="stop", at=repeated, reason="same_place_twice"
            )
    if len(rounds) >= ceiling:
        return ModelCommitRoundVerdictResult(
            verdict="stop", at=sorted(last_round), reason="ceiling"
        )
    return ModelCommitRoundVerdictResult(verdict="go_on", at=[], reason="new_place")
