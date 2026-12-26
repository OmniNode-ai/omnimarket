# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, plan and result of node_onex_uninstall_effect (OMN-25070 AC34)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumOnexUninstallStep(StrEnum):
    """One thing onex uninstall removes or switches off, in the order it does."""

    DELEGATION = "delegation"
    DASHBOARD = "dashboard"
    SIGN_OUT = "sign_out"
    ONEX = "onex"
    UV = "uv"
    PATH_LINE = "path_line"
    COMPLETION = "completion"
    SETTINGS = "settings"


class ModelOnexUninstallRequest(BaseModel):
    """What to remove, and whether to only list it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    remove_settings: bool = Field(
        default=False,
        description="Also sign out and remove ~/.onex (onex uninstall --all).",
    )
    dry_run: bool = Field(
        default=False, description="List what would be removed and remove nothing."
    )


class ModelOnexUninstallItem(BaseModel):
    """One line of the plan: what goes, and where it is or what happens to it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step: EnumOnexUninstallStep
    what: str
    where: str


class ModelOnexUninstallPlan(BaseModel):
    """The installed version and everything onex uninstall would remove."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    items: tuple[ModelOnexUninstallItem, ...]


class ModelOnexUninstallResult(BaseModel):
    """The plan, whether it was carried out, and what could not be done."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: ModelOnexUninstallPlan
    removed: bool = False
    warnings: tuple[str, ...] = ()
