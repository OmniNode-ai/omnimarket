# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bounded process-health payloads for the floor and the detailed report."""

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelProcessHealthPayloadPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    output_env: str = Field(min_length=1)
    state_dir_env: str = Field(min_length=1)
    state_relpath: str = Field(min_length=1)
    registry_relpath: str = Field(min_length=1)
    max_source_bytes: int = Field(gt=0)
    max_summary_bytes: int = Field(gt=0)
    detail_file: str = Field(pattern=r"^[a-z0-9-]+\.json\.gz$")
    projection: str = Field(min_length=1)
    projection_reads_relpath: str = Field(min_length=1)


class ModelProcessHealthPayloadRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_path: str
    bundle_path: str = ""
    now: AwareDatetime | None = None


class ModelProcessHealthPayloadResult(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", ser_json_bytes="base64", val_json_bytes="base64"
    )

    summary: bytes | None = None
    generated_at: AwareDatetime | None = None
    detail: bytes | None = None
    detail_file: str = ""
    reason: str = ""
    source: str = ""
