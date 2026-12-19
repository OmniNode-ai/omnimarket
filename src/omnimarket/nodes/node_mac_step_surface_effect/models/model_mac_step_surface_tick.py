# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Mac-step surfacing tick's typed settings (OMN-27737)."""

from __future__ import annotations

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ModelMacStepSurfaceTickSettings(BaseSettings):
    """What one tick reads: ``ONEX_LEDGER_BUS_READ_COMMAND`` names the paged bus read command and has no default.

    The other bounds are ``ONEX_MAC_STEP_SURFACE_<FIELD>``: the window of rows read, the page size, the page cap and the
    bound on one page's read.
    """

    model_config = SettingsConfigDict(
        env_prefix="ONEX_MAC_STEP_SURFACE_",
        extra="ignore",
        frozen=True,
        populate_by_name=True,
    )

    ledger_read_command: str = Field(
        default="",
        validation_alias=AliasChoices(
            "ONEX_LEDGER_BUS_READ_COMMAND", "ledger_read_command"
        ),
    )
    ledger_bus_lane: str = Field(
        default="",
        validation_alias=AliasChoices(
            "ONEX_LAB_FILL_LEDGER_BUS_LANE", "ledger_bus_lane"
        ),
    )
    workspace_root: str = Field(
        default="",
        validation_alias=AliasChoices("OMNIBASE_PATH", "workspace_root"),
    )
    window_hours: int = Field(default=24, ge=1)
    page_size: int = Field(default=200, ge=1)
    max_pages: int = Field(default=50, ge=1)
    page_timeout_seconds: int = Field(default=60, ge=1)
    # ONEX_MAC_STEP_RUN_INSTALL_REPOS: the repositories the branch installer accepts, comma separated; the run pass has no default.
    install_repos: str = Field(
        default="",
        validation_alias=AliasChoices(
            "ONEX_MAC_STEP_RUN_INSTALL_REPOS", "install_repos"
        ),
    )
