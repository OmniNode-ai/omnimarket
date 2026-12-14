# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One Rule A finding per migration file that turns row level security on with no policy."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelMigrationRlsPolicyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    clean: bool
    violations: tuple[str, ...] = ()
    terminal_failure_cause: str | None = None
