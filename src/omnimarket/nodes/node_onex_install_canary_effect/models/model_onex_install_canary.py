# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The install canary's request and its stage summary (OMN-19454, OMN-25070)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelOnexInstallCanaryRequest(BaseModel):
    """Where the install line comes from and how the run is set up."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    marketplace_json: Path = Field(
        description="omniclaude's .claude-plugin/marketplace.json, which publishes the install line"
    )
    work_dir: Path | None = Field(
        default=None,
        description="Folder for the run; a new temporary folder when unset",
    )
    plant_bad_pin: bool = Field(
        default=False,
        description="Replace the omninode-onex floor with an impossible one, so the install must fail",
    )
    pass_env: tuple[str, ...] = Field(
        default=(), description="Runner variables copied into the install environment"
    )
    model_url: str | None = Field(
        default=None,
        description="A model server's address; set, the run does onex setup against it and asks it one question",
    )
    model: str | None = Field(
        default=None,
        description="The model the server at model_url runs; required with it",
    )
    container_image: str | None = Field(
        default=None,
        description="Run inside a new container of this image (Ubuntu with uv); unset, run on this machine",
    )


class ModelOnexInstallCanaryStage(BaseModel):
    """One stage and what it printed or why it failed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: str
    status: str
    detail: str


class ModelOnexInstallCanaryResult(BaseModel):
    """The canary's summary; ``failed_stage`` is None only when every stage passed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hint: str
    plant_bad_pin: bool
    platform: str
    stages: tuple[ModelOnexInstallCanaryStage, ...]
    failed_stage: str | None
    work_dir: str | None = None
    home: str | None = None
