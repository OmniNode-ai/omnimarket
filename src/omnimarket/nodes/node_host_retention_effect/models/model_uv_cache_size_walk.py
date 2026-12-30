# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One limited size walk of a uv cache: what is asked and what it read."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    HostPath,
)


class ModelUvCacheSizeWalkRequest(BaseModel):
    """Size ``cache_dir`` with ``uv_binary`` on ``walk_cpus`` CPUs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    uv_binary: HostPath
    cache_dir: HostPath
    timeout_s: float = Field(gt=0, allow_inf_nan=False)
    walk_cpus: int = Field(ge=1)


class ModelUvCacheSizeWalk(BaseModel):
    """The size the walk read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bytes: int = Field(ge=0)
