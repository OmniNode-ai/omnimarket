# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Append request and result for node_commitment_writer_effect."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.commitment import ModelCommitmentRules
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelLedgerAppendRoute


class ModelCommitmentAppendRequest(BaseModel):
    """A commitment ask to append to the ledger."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: UUID
    rules: ModelCommitmentRules
    lane: str
    ask: str = ""
    owner: str = ""
    check: str = ""
    ticket: str | None = None
    requires: tuple[str, ...] = ()
    due: str = ""
    now: datetime = Field(default_factory=lambda: datetime.now(UTC))
    withdraw: str | None = None
    ask_file: str | None = None
    requires_csv: str = ""
    append: bool = False


class ModelCommitmentAppendResult(BaseModel):
    """The outcome of appending a commitment row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["accepted", "duplicate", "refused", "not_appended", "built"]
    row: str | None = None
    refusals: tuple[str, ...] = ()
    message: str = ""
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""


class ModelCommitmentWriterRoutes(BaseModel):
    """Routes for node_commitment_writer_effect."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_append: ModelLedgerAppendRoute


__all__ = [
    "ModelCommitmentAppendRequest",
    "ModelCommitmentAppendResult",
    "ModelCommitmentWriterRoutes",
]
