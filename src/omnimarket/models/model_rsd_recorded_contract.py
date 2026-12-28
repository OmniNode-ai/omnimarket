# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One contract file as it was recorded at one commit (OMN-28584).

Shared by the node that reads the blob and the node that judges it, so neither imports the other.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRsdRecordedContract(BaseModel):
    """The blob's text and digest, or why it could not be read. Never a replacement ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_ticket: str = Field(pattern=r"^OMN-[0-9]+$")
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    path: str
    sha256: str | None = None
    text: str | None = None
    unavailable: str = ""
