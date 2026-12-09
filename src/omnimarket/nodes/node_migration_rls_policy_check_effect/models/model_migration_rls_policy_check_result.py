# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Result of the node migration RLS policy check (OMN-24286)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelMigrationRlsPolicyCheckResult(BaseModel):
    """One line per violation; empty when every file is clean."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    violations: tuple[str, ...]
