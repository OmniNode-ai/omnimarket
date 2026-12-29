# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the migration view order check."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelMigrationViewOrderRequest(BaseModel):
    """The checkout to judge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo_root: str


class ModelMigrationViewOrderResult(BaseModel):
    """Refusals, and the notes that name open changes on the same views."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    violations: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
