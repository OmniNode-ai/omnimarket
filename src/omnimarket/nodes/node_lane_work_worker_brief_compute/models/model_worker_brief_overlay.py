# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The brief generator's overlay: the standing rules and the task line by verdict."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelWorkerBriefRule(BaseModel):
    """One standing rule, with a stable id the brief cites."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(..., pattern=r"^[a-z][a-z0-9_]*$")
    text: str = Field(..., min_length=1)


class ModelWorkerBriefOverlay(BaseModel):
    """Rules are rendered in declared order; a verdict's task line is looked up by class, then event, then default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["lane_work_worker_brief.v1"]
    brief_file_suffix: str = Field(..., pattern=r"^[A-Za-z0-9_.-]+\.md$")
    log_excerpt_limit: int = Field(..., ge=1)
    default_task: str = Field(..., min_length=1)
    task_by_verdict: dict[str, str] = Field(default_factory=dict)
    standing_rules: tuple[ModelWorkerBriefRule, ...] = Field(..., min_length=1)

    @model_validator(mode="after")
    def _unique_rule_ids(self) -> ModelWorkerBriefOverlay:
        ids = [rule.id for rule in self.standing_rules]
        if len(ids) != len(set(ids)):
            msg = "standing_rules ids must be unique"
            raise ValueError(msg)
        return self


__all__: list[str] = ["ModelWorkerBriefOverlay", "ModelWorkerBriefRule"]
