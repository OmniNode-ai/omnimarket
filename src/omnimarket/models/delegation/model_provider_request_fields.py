# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A request on its way to a provider, and the rules for its fields (OMN-26688)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelProviderRequestFieldsRequest(BaseModel):
    """The body of one chat request, with the address and the model it is for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    endpoint_url: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    provider: str | None = Field(
        default=None,
        description="The provider the backend's row names. Read only for an address "
        "that no provider of the catalogue has.",
    )
    fields: dict[str, Any]


class ModelProviderRequestFieldsResult(BaseModel):
    """The same body with only the fields that may be sent there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fields: dict[str, Any]


class ModelLeaveOutRule(BaseModel):
    """Fields that these models of these providers do not take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fields: frozenset[str] = Field(min_length=1)
    providers: frozenset[str] = Field(min_length=1)
    models: tuple[str, ...] = Field(min_length=1, description="Whole-id patterns.")
    page: str = Field(min_length=1)
    read: str = Field(min_length=1)
    says: str = Field(min_length=1)
    our_reading: bool = Field(
        default=False, description="The page does not say it: we concluded it."
    )


class ModelForcedThinkingRule(BaseModel):
    """Models that refuse to be told to stop thinking, wherever they are served."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    models: tuple[str, ...] = Field(min_length=1, description="Whole-id patterns.")
    page: str = Field(min_length=1)
    read: str = Field(min_length=1)
    says: str = Field(min_length=1)


class ModelOnlyToRule(BaseModel):
    """Fields that only these providers take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fields: frozenset[str] = Field(min_length=1)
    providers: frozenset[str] = Field(min_length=1)
    own_computer_or_network: bool = False
    own_names: tuple[str, ...] = Field(
        default=(),
        description="Endings of names that only an own network has.",
    )
    task_prefix: str | None = Field(
        default=None,
        description="What we put before the task with the thinking-off switch.",
    )
    page: str = Field(min_length=1)
    read: str = Field(min_length=1)


class ModelRequestFieldRules(BaseModel):
    """``request_field_rules`` of the overlay ``byok_provider_models.v1.yaml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    leave_out: tuple[ModelLeaveOutRule, ...]
    cannot_stop_thinking: tuple[ModelForcedThinkingRule, ...]
    only_to: tuple[ModelOnlyToRule, ...]


__all__ = [
    "ModelForcedThinkingRule",
    "ModelLeaveOutRule",
    "ModelOnlyToRule",
    "ModelProviderRequestFieldsRequest",
    "ModelProviderRequestFieldsResult",
    "ModelRequestFieldRules",
]
