# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The code graph's lookup answer as this orchestrator consumes it (OMN-21877)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_code_graph_lookup import (
    EnumCodeGraphQuestion,
    ModelLookupMatch,
)

IMPACT_CORRELATION_PREFIX = "impact"


def impact_correlation_id(handoff_key: str, request_id: UUID, ask_key: str) -> str:
    """The lookup correlation id: the handoff row, the request and the ask the answer belongs to."""
    return "|".join((IMPACT_CORRELATION_PREFIX, handoff_key, str(request_id), ask_key))


class ModelPrHandoffImpactAnswerIngress(BaseModel):
    """One ``code-graph-lookup-answered`` payload whose correlation id is an impact ask's.

    Reads only the declared fields (the transport's enrichment is ignored). A correlation id
    that is not one of this step's is refused: the topic carries every caller's answers.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(..., min_length=1)
    question: EnumCodeGraphQuestion
    repo: str = Field(..., min_length=1)
    status: Literal["found", "not-found", "failed"]
    answered_from: str | None = None
    matches: tuple[ModelLookupMatch, ...] = ()
    reason: str | None = None
    handoff_key: str = Field(default="", description="Derived from the correlation id.")
    request_correlation_id: UUID | None = Field(default=None, description="Derived.")
    ask_key: str = Field(default="", description="Derived.")

    @model_validator(mode="before")
    @classmethod
    def _derive(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        data = {k: v for k, v in data.items() if k in cls.model_fields}
        parts = str(data.get("correlation_id", "")).split("|")
        if len(parts) != 4 or parts[0] != IMPACT_CORRELATION_PREFIX:
            msg = "not an impact step lookup correlation id"
            raise ValueError(msg)
        return {
            **data,
            "handoff_key": parts[1],
            "request_correlation_id": UUID(parts[2]),
            "ask_key": parts[3],
        }


__all__: list[str] = [
    "IMPACT_CORRELATION_PREFIX",
    "ModelPrHandoffImpactAnswerIngress",
    "impact_correlation_id",
]
