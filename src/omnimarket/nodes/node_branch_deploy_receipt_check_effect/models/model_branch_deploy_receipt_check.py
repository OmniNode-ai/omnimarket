# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed hand-off facts and verdict of the branch-deploy receipt check."""

from pydantic import BaseModel, ConfigDict


class ModelBranchDeployReceiptCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    changed_files: tuple[str, ...]
    hand_off_texts: tuple[str, ...] = ()
    head_sha: str


class ModelBranchDeployReceiptCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    admitted: bool
    exit_code: int
    output_lines: tuple[str, ...]
