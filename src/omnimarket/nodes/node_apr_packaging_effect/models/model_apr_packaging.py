# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local input wheels and artifacts for the APR packaging operations."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelWheelInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    market: Path
    customer: Path


class ModelBuildRequest(ModelWheelInputs):
    release_config: Path
    output_dir: Path


class ModelCheckRequest(ModelWheelInputs):
    slim: Path


class ModelRenderRequest(ModelCheckRequest):
    installer_json: Path
    market_sha256: str
    output: Path


class ModelBuildResult(BaseModel):
    wheel: Path


class ModelCheckResult(BaseModel):
    full_version: str
    customer_version: str
    slim_version: str
    full_size: int
    slim_size: int
    namespace_file_count: int
    node_entry_point_count: int
    cli_entry_point_count: int


class ModelRenderResult(BaseModel):
    installer: Path
    sha256: str
