# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the goal check's ruling-admission check (OMN-18255).

The request carries the two things the caller read: the rolling ledger and the goal rule's ``ticket_roots``
as the settings store holds them. The result carries the lines the check prints, none when every goal
RULING row has an admission entry.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelGoalRulingAdmissionRequest(BaseModel):
    """The ledger text and the ticket roots the admission check compares."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ledger_text: str = Field(
        description="The rolling ledger: rows of ` | `-separated cells, `<ts> | <TYPE> | key=value | ... | text`."
    )
    ticket_roots: list[str] = Field(
        description="The ticket_roots of the goal_scope_ticket_rule overlay as the settings store holds them."
    )


class ModelGoalRulingAdmissionResult(BaseModel):
    """The lines the check prints: MISSING, UNKNOWN or NOTE lines, none when every goal ruling is admitted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: list[str] = Field(default_factory=list)


__all__ = ["ModelGoalRulingAdmissionRequest", "ModelGoalRulingAdmissionResult"]
