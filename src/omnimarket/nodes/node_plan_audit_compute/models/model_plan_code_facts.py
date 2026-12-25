# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Code graph facts of one plan's read commit and of the tip (OMN-16197).

Each record is one line of the graph's ``facts.jsonl``; the caller reads the graph
and passes the records in, so the audit runs no git and reads no repository.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModelPlanGraphFact(BaseModel):
    """The fields of one fact record the audit reads; the others are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    kind: str
    name: str
    file: str = ""
    line: int | None = None
    end_line: int | None = None
    props: dict[str, Any] = Field(default_factory=dict)


class ModelPlanCodeFacts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    read_commit: tuple[ModelPlanGraphFact, ...] = Field(
        description="Fact records at the commit the plan was written against"
    )
    tip: tuple[ModelPlanGraphFact, ...] = Field(
        description="Fact records at the current tip of the same repository"
    )

    @field_validator("read_commit", "tip")
    @classmethod
    def _holds_symbols(
        cls, facts: tuple[ModelPlanGraphFact, ...]
    ) -> tuple[ModelPlanGraphFact, ...]:
        # An empty graph would read every cited symbol as gone or unmapped.
        if not any(fact.kind == "symbol" for fact in facts):
            raise ValueError("the facts hold no symbol record")
        return facts
