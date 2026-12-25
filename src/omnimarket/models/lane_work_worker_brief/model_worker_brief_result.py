# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The generated worker brief (OMN-26698)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkerBriefResult(BaseModel):
    """The brief text and the file name the start step writes it under; the node writes no file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_id: str
    brief_file_name: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.md$")
    brief_text: str = Field(..., min_length=1)
    brief_sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    rule_ids: tuple[str, ...]
    task_source: str = Field(
        ..., description="The verdict key whose task line was used, or 'default'."
    )


__all__: list[str] = ["ModelWorkerBriefResult"]
