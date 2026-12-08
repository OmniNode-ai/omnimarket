# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex update node and the onex TUI share: the status of a plan and the request (OMN-25070).

The TUI imports these from here instead of reaching into node_onex_update_effect's models package.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumOnexUpdateStatus(StrEnum):
    UPDATE = "update"
    CURRENT = "current"
    AHEAD = "ahead"


class ModelOnexUpdateRequest(BaseModel):
    """What to update to, and whether to do it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    index_url: str | None = Field(
        default=None,
        description="Base of the package index JSON API; the endpoint catalog's when absent.",
    )
    find_links: str | None = Field(
        default=None, description="Extra local directory of wheels for uv."
    )
    target: str | None = Field(
        default=None, description="Version to update to; the latest when absent."
    )
    apply: bool = Field(default=False, description="Install, not only plan.")
