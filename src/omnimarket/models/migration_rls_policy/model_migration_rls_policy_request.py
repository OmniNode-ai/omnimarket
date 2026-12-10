# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node migration files to judge, each as its repository-relative path and its bytes."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelMigrationFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    sql: str


class ModelMigrationRlsPolicyRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    files: tuple[ModelMigrationFile, ...]
