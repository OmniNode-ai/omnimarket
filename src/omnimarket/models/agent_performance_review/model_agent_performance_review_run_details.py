# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Agent-reported run details captured when a task finishes."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StringConstraints,
    field_validator,
)

from omnimarket.models.agent_performance_review.model_agent_performance_review_secret_patterns import (
    credential_free_resource_name,
    credential_free_text,
)

_ToolName = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=120),
    AfterValidator(credential_free_text),
]


class ModelAgentPerformanceReviewResource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: Annotated[
        str,
        StringConstraints(strict=True, pattern=r"^[a-z][a-z0-9_]{0,63}$"),
        AfterValidator(credential_free_resource_name),
    ]
    value: (
        Annotated[StrictInt, Field(ge=0)]
        | Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]
    )
    unit: Annotated[
        str,
        StringConstraints(
            strict=True, strip_whitespace=True, min_length=1, max_length=32
        ),
        AfterValidator(credential_free_text),
    ]


class ModelAgentPerformanceReviewRunDetails(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    model: (
        Annotated[
            str,
            StringConstraints(
                strict=True, strip_whitespace=True, min_length=1, max_length=200
            ),
            AfterValidator(credential_free_text),
        ]
        | None
    ) = None
    tools: tuple[_ToolName, ...] = Field(default=(), max_length=64)
    resources: tuple[ModelAgentPerformanceReviewResource, ...] = Field(
        default=(), max_length=16
    )
    source: Literal["agent-reported"] = "agent-reported"

    @field_validator("tools")
    @classmethod
    def unique_tools(cls, tools: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(tools)) != len(tools):
            raise ValueError("tool names must be unique")
        return tools

    @field_validator("resources")
    @classmethod
    def unique_resource_names(
        cls, resources: tuple[ModelAgentPerformanceReviewResource, ...]
    ) -> tuple[ModelAgentPerformanceReviewResource, ...]:
        if len({resource.name for resource in resources}) != len(resources):
            raise ValueError("resource names must be unique")
        return resources
