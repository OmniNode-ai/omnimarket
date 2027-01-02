# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request to resolve the broker of the lane the door publishes on."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLaneBrokerRequest(BaseModel):
    """The lane, the config root the door's overlay names, and the process inputs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    config_root: str | None = None
    environ: dict[str, str] = Field(repr=False)
