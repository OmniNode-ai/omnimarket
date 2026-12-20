# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the batch pull door: one verified pull, its answer, and the session event that binds a machine to a tenant."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_gateway_tenant import ModelVerifiedClaims

# The gateway attach request bounds a machine's name (its edge_instance_id) at the same length.
MAX_RUNTIME_ID_CHARS = 255


class ModelBatchPullRequest(BaseModel):
    """One pull: the verified claims and the query as the machine sent it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: ModelVerifiedClaims
    runtime_id: str = Field(min_length=1, max_length=MAX_RUNTIME_ID_CHARS)
    cursor: str | None = None
    max_records: int | None = Field(default=None, ge=1)
    wait: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)


class ModelBatchPullResponse(BaseModel):
    """The door's answer; ``body`` is None for 204, which has none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status_code: int
    body: dict[str, object] | None = None


class ModelRuntimeSessionEvent(BaseModel):
    """The fields of a gateway session event that say which tenant a machine attached for."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_type: str
    session_id: str
    tenant_id: str
    edge_instance_id: str
    emitted_at: datetime
    served_models: tuple[str, ...] = ()


__all__ = [
    "MAX_RUNTIME_ID_CHARS",
    "ModelBatchPullRequest",
    "ModelBatchPullResponse",
    "ModelRuntimeSessionEvent",
]
