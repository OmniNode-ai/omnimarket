# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts of one delivery, and the request and result of the no-op decision."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_request_noop import EnumRequestNoop


class ModelRequestNoopFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_request: bool
    projected: bool
    has_tenant: bool
    has_run_id: bool
    has_prompt: bool
    held: bool


class ModelProjectionRequestNoopComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: ModelRequestNoopFacts


class ModelProjectionRequestNoopComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_noop: EnumRequestNoop
