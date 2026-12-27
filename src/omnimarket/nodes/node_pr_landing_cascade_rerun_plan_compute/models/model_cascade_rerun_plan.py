# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cascade reruns of one landing tick: what the plan reads and the plan with its rows."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCascadeAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: str = Field(min_length=1)


class ModelCascadeOutcome(BaseModel):
    """What the GitHub landing effect answered for one rerun."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: str = Field(min_length=1)
    detail: str = ""
    elapsed_s: float = 0.0


class ModelCascadeRerunPlanRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    actions: tuple[ModelCascadeAction, ...] = Field(
        default=(),
        description="The decision's actions; a PR with a PR action is left to it.",
    )
    rerun_now: dict[str, str] = Field(
        default_factory=dict,
        description="Per watcher key repo#n, the head whose companion or named blocker merged or closed this tick.",
    )
    shared_base_wait: tuple[str, ...] = Field(
        default=(), description="Watcher keys that await the landing base and fresh CI."
    )
    results: dict[str, ModelCascadeOutcome] = Field(
        default_factory=dict,
        description="The effect's outcome per rerun the plan asked for, when the caller has performed them.",
    )


class ModelCascadeRerun(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: str
    head_sha: str


class ModelCascadeRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = "cascade_rerun"
    subject: str
    head_sha: str
    lease_id: str | None = None
    outcome: str
    detail: str
    elapsed_s: float = 0.0


class ModelCascadeRerunPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reruns: tuple[ModelCascadeRerun, ...]
    skipped: dict[str, str]
    rows: tuple[ModelCascadeRow, ...]


__all__: list[str] = [
    "ModelCascadeAction",
    "ModelCascadeOutcome",
    "ModelCascadeRerun",
    "ModelCascadeRerunPlan",
    "ModelCascadeRerunPlanRequest",
    "ModelCascadeRow",
]
