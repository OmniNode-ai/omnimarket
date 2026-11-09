# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""J-cycle join (piece 14 to piece 9) request, result and policy (OMN-22973).

The policy is the ``join_j_cycle`` section of the decision node's contract: the join id, the two piece numbers, the
emitting node's name and the typed failure codes. Nothing in the handler spells one of them.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_join_j8 import (
    UPSTREAM_FAILURE_PREFIX,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_review_receipt import (
    ModelLandingReviewRung,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    PR_KEY_PATTERN,
)


class EnumJoinJCycleOutcome(StrEnum):
    MERGEABLE = "mergeable"
    HELD_MISSING = "held_missing"
    HELD_WRONG_HEAD = "held_wrong_head"
    HELD_UNSIGNED = "held_unsigned"
    HELD_BLOCKED = "held_blocked"
    HELD_UNTYPED_RUNG = "held_untyped_rung"
    HELD_OTHER = "held_other"


class ModelJoinJCyclePolicy(BaseModel):
    """The contract's ``join_j_cycle`` section: the join, its two pieces, the emitting node and the typed failure codes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    join_id: str = Field(pattern=r"^J(\d{1,2}|-cycle)$")
    from_piece: int = Field(ge=1, le=18)
    to_piece: int = Field(ge=1, le=18)
    emission_node: str = Field(min_length=1)
    missing_failure_code: str = Field(min_length=1)
    wrong_head_failure_code: str = Field(min_length=1)
    unsigned_failure_code: str = Field(min_length=1)
    blocked_failure_code: str = Field(min_length=1)
    untyped_rung_failure_code: str = Field(min_length=1)
    not_merged_failure_code: str = Field(min_length=1)

    @field_validator(
        "missing_failure_code",
        "wrong_head_failure_code",
        "unsigned_failure_code",
        "blocked_failure_code",
        "untyped_rung_failure_code",
    )
    @classmethod
    def _upstream_shape(cls, value: str) -> str:
        if not value.startswith(UPSTREAM_FAILURE_PREFIX):
            raise ValueError(
                f"a refusal code must start with {UPSTREAM_FAILURE_PREFIX!r}: the floor reads a failure that never "
                "started as a join refusal only then"
            )
        return value


class ModelJoinJCycleRequest(BaseModel):
    """One PR of a tick's facts, judged under the correlation id piece 14's review chain carries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    pr: str = Field(pattern=PR_KEY_PATTERN)
    facts: ModelLandingFacts


class ModelJoinJCycleResult(BaseModel):
    """The join's answer. ``absent_rungs`` names every rung of the review that gave no vote, whatever the outcome."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumJoinJCycleOutcome
    correlation_id: str
    failure_code: str | None = None
    detail: str = ""
    merge_head: str | None = None
    skip_reason: str | None = None
    absent_rungs: tuple[ModelLandingReviewRung, ...] = ()


__all__ = [
    "EnumJoinJCycleOutcome",
    "ModelJoinJCyclePolicy",
    "ModelJoinJCycleRequest",
    "ModelJoinJCycleResult",
]
