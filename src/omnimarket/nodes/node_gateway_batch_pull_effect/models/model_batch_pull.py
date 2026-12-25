# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the batch pull door: one verified pull and its answer."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_gateway_tenant import ModelVerifiedClaims
from omnimarket.models.model_runtime_session_event import MAX_RUNTIME_ID_CHARS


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


__all__ = [
    "ModelBatchPullRequest",
    "ModelBatchPullResponse",
]
