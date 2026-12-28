# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which recorded contract to read (OMN-28584)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelRsdRecordedContractRequest(BaseModel):
    """A local repository, a full commit and the expected ticket. No ref name is accepted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository_path: Path
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_ticket: str = Field(pattern=r"^OMN-[0-9]+$")
