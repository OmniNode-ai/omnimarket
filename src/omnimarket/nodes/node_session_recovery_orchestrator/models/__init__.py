# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the session recovery orchestrator (OMN-27484)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelCapture(BaseModel):
    """One operator capture row, as the capture reader (RC.3) returns it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stamp: str = Field(description="The said= time, UTC.")
    prompt_id: str = Field(description="The operator prompt id (uuid text).")
    kind: str = Field(
        default="", description="Classified kind; empty when unclassified."
    )
    text: str = Field(description="The captured words.")


class ModelRecoveryCapturesResult(BaseModel):
    """The captures read from the ledger, oldest first."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    captures: tuple[ModelCapture, ...] = ()


class ModelPromise(BaseModel):
    """One self-addressed promise, as the due reader (RC.5) returns it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stamp: str
    status: Literal["overdue", "pending", "conditional", "acked"]
    due: str | None = None
    condition: str | None = None
    text: str


class ModelCommitmentPromisesRequest(BaseModel):
    """Which lane's promises to read, and the time to judge them at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    now: datetime


class ModelCommitmentPromisesResult(BaseModel):
    """The lane's promises that are still owed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    promises: tuple[ModelPromise, ...] = ()


class ModelSessionRecoveryRequest(BaseModel):
    """One recovery read: the ledger text of the window and the limits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_text: str
    session_lane: str
    window_from: datetime
    now: datetime
    soft_budget_tokens: int = Field(default=6000, ge=0)
    render_ceiling_tokens: int = Field(default=12000, ge=0)
    hard_limit_tokens: int = Field(default=20000, ge=1)


class ModelSessionRecoveryResult(BaseModel):
    """The rendered block, its trailer and what was cut or dropped by kind."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block: str
    trailer: str
    dropped: dict[str, int] = Field(default_factory=dict)
    stamps: tuple[str, ...] = ()
    degraded: bool = False


__all__ = [
    "ModelCapture",
    "ModelCommitmentPromisesRequest",
    "ModelCommitmentPromisesResult",
    "ModelPromise",
    "ModelRecoveryCapturesResult",
    "ModelSessionRecoveryRequest",
    "ModelSessionRecoveryResult",
]
