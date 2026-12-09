# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request of the node migration RLS policy check (OMN-24286)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ModelMigrationRlsPolicyCheckRequest(BaseModel):
    """The repository root whose node migrations are judged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: Path
