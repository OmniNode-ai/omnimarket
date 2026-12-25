# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required status-check contexts one audited branch carried when it was read."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelBranchProtectionRequiredContexts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    branch: str
    contexts: tuple[str, ...]


__all__ = ["ModelBranchProtectionRequiredContexts"]
