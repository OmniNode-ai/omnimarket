# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A delegation sent to one of the user's own machines, and what became of it."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_gateway_tenant import ModelVerifiedClaims
from omnimarket.nodes.node_gateway_batch_pull_effect.models.model_batch_pull import (
    MAX_RUNTIME_ID_CHARS,
)

# The named ends of a call that was not answered, as the request's error says them. None is a cloud model.
ERROR_OFFLINE = "own-machine-offline"
ERROR_SILENT_PAST_LIMIT = "own-machine-timeout"
ERROR_FAILED = "own-machine-failed"
ERROR_TENANT = "own-machine-tenant-refused"


class ModelOwnMachineCall(BaseModel):
    """One call: the tenant of the verified token, the machine it was addressed to, and its time limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: ModelVerifiedClaims
    runtime_id: str = Field(min_length=1, max_length=MAX_RUNTIME_ID_CHARS)
    correlation_id: UUID
    started_at: datetime
    time_limit_s: float = Field(gt=0.0, allow_inf_nan=False)


class ModelOwnMachineOutcome(BaseModel):
    """What the bus says of a call: answered (with the receipt), failed (with a named error) or still waiting."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["answered", "failed", "pending"]
    error: str | None = None
    model: str | None = None
    machine: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


__all__ = [
    "ERROR_FAILED",
    "ERROR_OFFLINE",
    "ERROR_SILENT_PAST_LIMIT",
    "ERROR_TENANT",
    "ModelOwnMachineCall",
    "ModelOwnMachineOutcome",
]
