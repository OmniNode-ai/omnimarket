# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The write of one worker brief file, and its answer (OMN-26823)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator

_FILE_NAME = r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.md$"
_SHA256 = r"^[0-9a-f]{64}$"


class ModelWorkerBriefWriteRequest(BaseModel):
    """The brief text, the file name the brief node chose, and the directory the settings store names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_id: str = Field(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    directory: str = Field(..., min_length=2)
    brief_file_name: str = Field(..., pattern=_FILE_NAME)
    brief_text: str = Field(..., min_length=1)
    brief_sha256: str = Field(..., pattern=_SHA256)

    @field_validator("directory")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not value.startswith("/") or ".." in value.split("/"):
            msg = "directory must be an absolute path with no '..' part"
            raise ValueError(msg)
        return value


class ModelWorkerBriefWriteResult(BaseModel):
    """The path the brief now sits at, with the digest read back from the written file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow_id: str
    brief_path: str = Field(..., min_length=1)
    brief_sha256: str = Field(..., pattern=_SHA256)
    bytes_written: int = Field(..., ge=1)


__all__: list[str] = ["ModelWorkerBriefWriteRequest", "ModelWorkerBriefWriteResult"]
