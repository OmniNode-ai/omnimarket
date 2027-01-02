# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pre-runtime lab proof prejudge result (OMN-23642)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabPrejudgeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., min_length=1)
    pr_number: int = Field(..., ge=1)
    head: str = Field(..., min_length=1)
    can_pass: bool
    unlisted_nodes: tuple[str, ...] = ()
    undeclared_nodes: tuple[str, ...] = ()
    missing_proof_nodes: tuple[str, ...] = ()
    evidence: str = Field(..., min_length=1)
