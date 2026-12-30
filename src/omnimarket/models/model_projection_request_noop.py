# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts of one delivery, what is published about it, and the node's request and result."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_projection_noop_reason import (
    NOOP_REASON_KEY,
    EnumProjectionNoopReason,
)


class ModelRequestNoopFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_request: bool
    projected: bool
    has_tenant: bool
    has_run_id: bool
    has_prompt: bool
    held: bool


class ModelRequestNoopCapture(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_request: bool
    has_tenant: bool
    has_run_id: bool
    has_prompt: bool
    held: bool


class ModelRequestNoopFields(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumProjectionNoopReason | None = Field(serialization_alias=NOOP_REASON_KEY)


class ModelProjectionRequestNoopComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: ModelRequestNoopFacts


class ModelProjectionRequestNoopComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_noop: ModelRequestNoopFields


class EnumRequestNoopStage(StrEnum):
    """One closed set of the protocol."""

    LOOK_UP = "look_up"
    CALL = "call"
    RESULT = "result"


class ModelRequestNoopFailure(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: EnumRequestNoopStage
    error_type: str


class ModelRequestNoopAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fields: ModelRequestNoopFields
    log_error_type: bool
