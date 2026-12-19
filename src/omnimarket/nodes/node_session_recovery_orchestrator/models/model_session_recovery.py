# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and reader-port item models of the session recovery block."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PromiseState = Literal["overdue", "pending", "conditional", "acked"]


class ModelCaptureItem(BaseModel):
    """One operator capture as the capture reader returns it (plan task RC.3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_id: str = Field(..., min_length=1)
    said_at: str = Field(..., min_length=1)
    kind: str | None = None
    text: str


class ModelPromiseItem(BaseModel):
    """One un-ACKed self-addressed message as the due reader returns it (plan task RC.5)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stamp: str = Field(..., min_length=1)
    state: PromiseState
    due: str | None = None
    condition: str | None = None
    text: str


class ModelSessionRecoveryRequest(BaseModel):
    """What one recovery render reads: ledger rows in append order, the window and the limits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_rows: tuple[str, ...]
    session_lane: str = Field(..., min_length=1)
    window_from: str = Field(..., min_length=1)
    as_of: str = Field(..., min_length=1)
    ledger_seq: int = Field(..., ge=0)
    soft_budget_tokens: int = Field(default=6000, ge=0)
    render_ceiling_tokens: int = Field(default=12000, ge=0)
    hard_limit_tokens: int = Field(default=20000, ge=1)
    prompt_ids: tuple[str, ...] = Field(
        default=(),
        description=(
            "Operator prompt ids of the session in capture order, the set the trailer range is "
            "checked against; empty means the ids of the captures read."
        ),
    )


class ModelSessionRecoveryResult(BaseModel):
    """The rendered block with its trailer and a per-kind account of what was shown, cut and dropped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block: str
    trailer: str
    reviewed_range: str | None
    rendered_by_kind: dict[str, int]
    counted_by_kind: dict[str, int]
    dropped_by_kind: dict[str, int]
    degraded_by_kind: dict[str, int]
    estimated_tokens: int = Field(..., ge=0)


__all__: list[str] = [
    "ModelCaptureItem",
    "ModelPromiseItem",
    "ModelSessionRecoveryRequest",
    "ModelSessionRecoveryResult",
    "PromiseState",
]
