# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``goal_scope`` overlay document through.

The document is the one the landing controller and the throughput tick read (``ModelGoalScope`` and the tick facts
handler): the pull requests the landing goal counts. A set of one list key is validated against the whole document, so
a malformed reference or a wrong type is refused with nothing written. A pull request reference is ``<repo>#<n>``.
Keys the readers own and this model does not name are kept as they are. No secret lives here.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictStr

#: A pull request reference: ``<repo>#<number>``.
PrRef = Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_.-]+#\d+$")]


class ModelGoalScopeOverlay(BaseModel):
    """The ``goal_scope`` overlay document, as far as a set may touch it."""

    model_config = ConfigDict(frozen=True, extra="allow", strict=True)

    in_scope_prs: list[PrRef] = Field(default_factory=list)
    prerequisite_prs: list[PrRef] = Field(default_factory=list)
    paused_prs: list[PrRef] = Field(default_factory=list)


__all__ = ["ModelGoalScopeOverlay", "PrRef"]
