# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Append request and result for node_commitment_writer_effect."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from omnimarket.models.commitment import ModelCommitmentRules


class ModelCommitmentAppendRequest(BaseModel):
    """A commitment ask to append to the ledger."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_id: UUID
    rules: ModelCommitmentRules
    lane: str
    ask: str
    owner: str
    check: str
    ticket: str | None = None
    requires: tuple[str, ...] = ()
    due: str = ""


class ModelCommitmentAppendResult(BaseModel):
    """The outcome of appending a commitment row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["accepted", "duplicate", "refused", "not_appended"]
    row: str | None = None
    refusals: tuple[str, ...] = ()
    message: str = ""


__all__ = ["ModelCommitmentAppendRequest", "ModelCommitmentAppendResult"]
