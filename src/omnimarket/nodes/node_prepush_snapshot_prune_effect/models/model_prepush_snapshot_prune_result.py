# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The entries a prune removed."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPrepushSnapshotPruneResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    removed: list[str]
