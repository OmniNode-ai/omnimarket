# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared environment an entry links to, or why it could not be prepared."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPrepushSnapshotEnvResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    env_dir: str = ""
    built: bool = False
    error: str = ""
