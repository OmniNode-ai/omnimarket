# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and verdict of the delegation gate lane check (OMN-25384)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelDelegationGateLaneCheckRequest(BaseModel):
    """Repository checkout whose delegation nightly is judged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo_root: str = "."


class ModelDelegationGateLaneCheckResult(BaseModel):
    """Verdict; every violation is one line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["success", "failure"]
    admitted: bool
    exit_code: int
    violations: tuple[str, ...]
    output_lines: tuple[str, ...]
