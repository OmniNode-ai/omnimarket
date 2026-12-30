# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The snapshot tree to prepare an environment for, and the cache entry that uses it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPrepushSnapshotEnvRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tree: str
    entry: str
    uv: str
