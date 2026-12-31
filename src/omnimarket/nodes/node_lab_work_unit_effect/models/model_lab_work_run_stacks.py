# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``run_stacks``: how the stack of a lab run is named and ended."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabWorkRunStacks(BaseModel):
    """Which containers are a lab run's, and the calls that list and stop them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project_prefix: str = Field(..., min_length=1)
    run_id_variables: tuple[str, ...] = Field(..., min_length=1)
    run_id_patterns: tuple[str, ...] = Field(..., min_length=1)
    protected_project_prefixes: tuple[str, ...]
    executable: str = Field(..., min_length=1)
    list_args: tuple[str, ...] = Field(..., min_length=1)
    stop_args: tuple[str, ...] = Field(..., min_length=1)
    command_timeout_seconds: int = Field(..., gt=0)


__all__ = ["ModelLabWorkRunStacks"]
