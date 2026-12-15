# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the landing worker release node (OMN-27682)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class EnumWorkerReleaseOperation(StrEnum):
    RELEASE = "release"
    DISCARD_RESULT = "discard_result"


class ModelWorkerLeaseFact(BaseModel):
    """The released lease as the decision's previous state carried it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    lease_id: int
    pr: str = ""
    engine: str = ""
    dispatched_at: str = ""


class ModelWorkerReleaseRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    correlation_id: UUID
    operation: EnumWorkerReleaseOperation
    lease_id: int
    now: str
    lease: ModelWorkerLeaseFact | None = None
    subject: str = ""
    head_sha: str | None = None


class ModelWorkerReleaseResult(BaseModel):
    """One controller-shaped outcome row: kind, lease id, outcome and the writes performed."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str
    lease_id: int
    outcome: str
    detail: str = ""
    subject: str = ""
    head_sha: str | None = None
    idempotency_key: str = ""
    replayed: bool = False
    writes: tuple[str, ...] = ()
