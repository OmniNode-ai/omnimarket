# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plan of an onex update: what is installed, what comes and what has to be loaded.

node_onex_update_effect makes it, and the onex TUI shows it in its update window (OMN-26620 AC232).
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.exact_parts import Part
from omnimarket.models.onex_update import EnumOnexUpdateStatus


class ModelOnexPinChange(BaseModel):
    """One distribution the update moves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    installed: str | None
    target: str


class ModelOnexExactParts(BaseModel):
    """The files that the target is made of, as its release names them (OMN-26620 AC229)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    parts: tuple[Part, ...]
    missing: tuple[Part, ...]
    """Those of them that the installed onex does not have."""
    from_installed: bool
    """Whether the new environment starts from the installed one."""
    news: tuple[str, ...] = ()

    @property
    def size(self) -> int:
        """The bytes that the update needs, whether they are loaded already or not."""
        return sum(part.size for part in self.missing)


class ModelOnexUpdatePlan(BaseModel):
    """The installed version, the target and what differs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumOnexUpdateStatus
    installed: str
    target: str
    changes: tuple[ModelOnexPinChange, ...] = ()
    exact: ModelOnexExactParts | None = None
    """None where uv chooses and loads the files itself (AC237)."""
    released: datetime | None = None
    here: int = 0
    """The bytes of ``exact.missing`` that are on this computer already (AC230)."""
    takes: float | None = None
    """How many seconds the update takes at the speed of the last load; None without one."""
