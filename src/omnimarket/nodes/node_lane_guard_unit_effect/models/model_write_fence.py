# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed declaration, input and result of the lane write fence (OMN-28167)."""

from pydantic import BaseModel, ConfigDict, Field


class ModelWriteFenceDeclaration(BaseModel):
    """The contract's ``write_fence`` section."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    settings_overlay_id: str = Field(min_length=1)
    store_snapshot_root: str = Field(min_length=1)
    host_name_env: str = Field(min_length=1)
    report_env: str = Field(min_length=1)
    fenced_env: str = Field(min_length=1)
    unit_env: str = Field(min_length=1)
    temp_env_names: tuple[str, ...] = Field(min_length=1)
    max_named: int = Field(ge=1)
    max_links: int = Field(ge=1)
    min_landlock_abi: int = Field(ge=1)
    poll_ms: int = Field(ge=1)
    own_paths: tuple[str, ...] = Field(min_length=1)
    lane_paths: tuple[str, ...] = ()
    device_paths: tuple[str, ...] = Field(min_length=1)


class ModelWriteFenceRequest(BaseModel):
    """Run ``command`` so that it, and every process it starts, can write only under ``writable``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: tuple[str, ...] = Field(min_length=1)
    writable: tuple[str, ...] = Field(min_length=1)
    temp_dir: str | None = None
    closed_sockets: tuple[str, ...] = ()
    socket_profile: str | None = None
    report_path: str | None = None


class ModelWriteFenceResult(BaseModel):
    """What one fenced run did. ``refused_writes`` names each write the fence turned down, once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    refused_writes: tuple[str, ...] = ()
    refusal: str | None = None
