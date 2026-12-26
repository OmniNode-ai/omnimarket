# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the onex update node and the onex TUI share: the status of a plan, the request and the
steps of a running update (OMN-25070).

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


class ModelOnexUpdateStep(BaseModel):
    """What an update does right now, for the person who waits (OMN-26620 AC228)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    percent: int
    doing: str
    """The step in plain words; empty at the start and at the end."""
    seconds: int
    """How long the update has been running."""
    note: str = ""
    """One sentence to show once, when the update takes long."""
    there: int = 0
    """The bytes that have arrived, while files are loaded (OMN-26620 AC231)."""
    everything: int = 0
    """The bytes of all files that are loaded; 0 when that is not known."""
    speed: float | None = None
    """Bytes a second; None while that is not known yet, 0 when nothing arrives."""
    left: float | None = None
    """Seconds until the update is done; None when that cannot be said."""
    ready: bool = False
    """The new onex stands checked beside the installed one, and waits for the word to take
    its place (OMN-26620 AC233)."""

    @property
    def phase(self) -> int:
        """Which of the four steps this is: the list, the files, the check or the switch."""
        if self.everything:
            return 1
        if self.percent < 86:
            return 1 if self.percent >= 10 else 0
        return 3 if self.percent >= 98 else 2

    @property
    def line(self) -> str:
        """The step and the time, as they stand with the bar."""
        return f"{self.doing}, {self.time}" if self.doing else ""

    @property
    def time(self) -> str:
        return f"{self.seconds // 60}:{self.seconds % 60:02d}"
