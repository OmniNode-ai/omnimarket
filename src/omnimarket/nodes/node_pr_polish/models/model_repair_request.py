# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What PR polish sends to the delegation coordinator, and what came of it (OMN-28278)."""

from __future__ import annotations

from omnibase_core.models.contracts.subcontracts import ModelRequestResponseConfig
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_dispatch_worker_execution_effect import (
    ModelDispatchWorkerDelegationPayload,
)


class ModelRepairRequestBatch(BaseModel):
    """The repair requests one PR polish run has to have answered."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    payloads: tuple[ModelDispatchWorkerDelegationPayload, ...]
    config: ModelRequestResponseConfig
    environment: str = Field(min_length=1)
    wait_seconds: int = Field(ge=1)


class ModelRepairRequestOutcome(BaseModel):
    """``failure`` is empty only when every request got a completed answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requests_sent: int = Field(default=0, ge=0)
    status: str = Field(min_length=1)
    failure: str = ""


class ModelPrPolishSettings(BaseModel):
    """PR polish's record in the settings store; no default lives in the repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    delegation_answer_wait_seconds: int = Field(ge=1)


__all__ = [
    "ModelPrPolishSettings",
    "ModelRepairRequestBatch",
    "ModelRepairRequestOutcome",
]
