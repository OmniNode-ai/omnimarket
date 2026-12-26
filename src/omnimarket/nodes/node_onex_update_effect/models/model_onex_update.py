# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The result of node_onex_update_effect, and the plan that the onex TUI shows too (OMN-25070)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_onex_update_plan import (
    ModelOnexExactParts,
    ModelOnexPinChange,
    ModelOnexUpdatePlan,
)
from omnimarket.models.onex_update import EnumOnexUpdateStatus

__all__ = [
    "EnumOnexDashboardAfterUpdate",
    "EnumOnexUpdateStatus",
    "ModelOnexExactParts",
    "ModelOnexPinChange",
    "ModelOnexUpdatePlan",
    "ModelOnexUpdateResult",
]


class EnumOnexDashboardAfterUpdate(StrEnum):
    NOT_RUNNING = "not_running"
    RESTARTED = "restarted"
    RESTART_FAILED = "restart_failed"


class ModelOnexUpdateResult(BaseModel):
    """The plan and what was done with it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: ModelOnexUpdatePlan
    applied: bool = False
    dashboard: EnumOnexDashboardAfterUpdate = EnumOnexDashboardAfterUpdate.NOT_RUNNING
