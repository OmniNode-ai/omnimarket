# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, plan and result of node_onex_update_effect (OMN-25070)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

PYPI_INDEX_URL = "https://pypi.org/pypi"  # url-authority-ok: the public package index the customer package is published to; the customer machine has no routing authority


class EnumOnexUpdateStatus(StrEnum):
    UPDATE = "update"
    CURRENT = "current"
    AHEAD = "ahead"


class EnumOnexDashboardAfterUpdate(StrEnum):
    NOT_RUNNING = "not_running"
    RESTARTED = "restarted"
    RESTART_FAILED = "restart_failed"


class ModelOnexUpdateRequest(BaseModel):
    """What to update to, and whether to do it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index_url: str = Field(
        default=PYPI_INDEX_URL, description="Base of the package index JSON API."
    )
    find_links: str | None = Field(
        default=None, description="Extra local directory of wheels for uv."
    )
    target: str | None = Field(
        default=None, description="Version to update to; the latest when absent."
    )
    apply: bool = Field(default=False, description="Install, not only plan.")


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
