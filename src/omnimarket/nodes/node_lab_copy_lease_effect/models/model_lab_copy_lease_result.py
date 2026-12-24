# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one pass read and did."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_copy_lease_effect.models.enum_lab_copy_action import (
    EnumLabCopyAction,
)


class ModelLabCopyVerdict(BaseModel):
    """One copy: its lease, the decision and what was changed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    action: EnumLabCopyAction
    detail: str = ""
    holder: str | None = None
    created_at: str | None = None
    expires_at: str | None = None
    switched: tuple[str, ...] = Field(
        default=(), description="Workloads and CronJobs the decision covers."
    )
    applied: bool = False


class ModelLabCopyLeaseResult(BaseModel):
    """The pass over every judged copy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    copies: tuple[ModelLabCopyVerdict, ...]
