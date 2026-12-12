# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of node_session_recovery_orchestrator (OMN-27484, plan task RC.6).

The caller reads (the ledger text, the queued outbox rows, the captured prompts, the live lanes) and the
node decides what the recovery block holds. Nothing here reads a clock, a file or the bus.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelCaptureRecord(BaseModel):
    """One operator prompt as the capture reader returns it, parts already joined."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_id: str = Field(min_length=1)
    said_at: str = Field(min_length=1)
    text: str
    kind: str | None = None  # None: never classified, still mandatory


class ModelSessionRecoveryRequest(BaseModel):
    """What the recovery block is read from, and the limits it is held to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_text: str
    now: datetime
    session_lane: str = Field(min_length=1)
    captures: tuple[ModelCaptureRecord, ...] = ()
    outbox_rows: tuple[str, ...] = ()  # queued rows, not yet ledger-visible
    live_lanes: tuple[str, ...] | None = (
        None  # None: liveness not read, no lane called dead
    )
    window_from: datetime | None = (
        None  # the session CLAIM time; the floor applies when later
    )
    window_floor_hours: int = Field(default=12, ge=1)
    budget_tokens: int = Field(default=6000, ge=1)
    render_ceiling_tokens: int = Field(default=12000, ge=1)
    hard_limit_tokens: int = Field(default=20000, ge=1)
    mode: Literal["block", "index"] = "block"


class ModelSessionRecoveryResult(BaseModel):
    """The block (or the index rollup), its trailer, and what was cut or dropped by kind."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_text: str
    trailer: str
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    dropped_by_kind: dict[str, int] = Field(default_factory=dict)
    rows_to_append: tuple[
        str, ...
    ] = ()  # always empty: the synchronous phase writes nothing
    index_entries: tuple[str, ...] = ()
