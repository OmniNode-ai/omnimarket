# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the command door: the verified caller, one stored command, one stored result."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelVerifiedClaims,
)


class ModelSendRequest(BaseModel):
    """What a cloud-side sender posts. `tenant_id` is optional and only ever compared with the token's tenant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_runtime_id: str = Field(min_length=1, max_length=128)
    kind: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any]
    correlation_id: str | None = Field(default=None, min_length=1, max_length=128)
    tenant_id: str | None = None


class ModelResultRequest(BaseModel):
    """What a runtime posts back for one pulled command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command_id: str = Field(min_length=1)
    runtime_id: str = Field(min_length=1, max_length=128)
    status: str = Field(pattern=r"^(ok|refused|error)$")
    answer: str | None = None
    receipt: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class ModelStoredCommand(BaseModel):
    """One command held by the door, keyed by the tenant the sender's token carried."""

    model_config = ConfigDict(extra="forbid")

    command_id: str
    tenant_id: str
    target_runtime_id: str
    kind: str
    payload: dict[str, Any]
    correlation_id: str
    origin_subject: str
    enqueued_at: float
    delivered_at: float | None = None
    delivery_count: int = 0
    result: ModelResultRequest | None = None


class ModelDoorResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status_code: int
    body: dict[str, Any] | None


__all__ = [
    "ModelDoorResponse",
    "ModelResultRequest",
    "ModelSendRequest",
    "ModelStoredCommand",
    "ModelVerifiedClaims",
]
