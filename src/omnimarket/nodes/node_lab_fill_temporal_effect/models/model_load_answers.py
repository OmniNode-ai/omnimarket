# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one ledger message a stored line that ended refused sends its loader (OMN-28304)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelLoaderNoticeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sender: str
    loader: str
    lane: str
    #: ``-`` for a line that names no ticket.
    ticket: str
    reason: str
    at: AwareDatetime


class ModelLoaderNotice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The whole MSG row, as the ledger takes it.
    row: str
