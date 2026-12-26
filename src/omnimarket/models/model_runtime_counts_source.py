# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the open-runs route reads, as its contract declares it (OMN-27589)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRuntimeCountsSource(BaseModel):
    """What a runtime_counts route reads, and the database binding it reads through."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database_env: str = Field(
        description="Environment variable naming the DSN of the runtime's own database role."
    )
    claims_relation: str = Field(
        pattern=r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$",
        description="The schema-qualified command claims table.",
    )
    terminal_slot_prefix: str = Field(
        description="Key prefix of the row that records a command's terminal."
    )
    statement_timeout_ms: int = Field(ge=1)


__all__ = ["ModelRuntimeCountsSource"]
