# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, plan and result of node_onex_update_effect (OMN-25070)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.events.onex_update import EnumOnexUpdateStatus


class EnumOnexDashboardAfterUpdate(StrEnum):
    NOT_RUNNING = "not_running"
    RESTARTED = "restarted"
    RESTART_FAILED = "restart_failed"


class ModelOnexPinChange(BaseModel):
    """One distribution the update moves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    installed: str | None
    target: str


class ModelOnexUpdatePlan(BaseModel):
    """The installed version, the target and what differs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumOnexUpdateStatus
    installed: str
    target: str
    changes: tuple[ModelOnexPinChange, ...] = ()


class ModelOnexUpdateResult(BaseModel):
    """The plan and what was done with it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: ModelOnexUpdatePlan
    applied: bool = False
    dashboard: EnumOnexDashboardAfterUpdate = EnumOnexDashboardAfterUpdate.NOT_RUNNING
