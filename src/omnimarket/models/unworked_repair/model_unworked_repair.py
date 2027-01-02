# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the unworked-change repair decision reads and answers (OMN-28126 AC8)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "ModelUnworkedRepair",
    "ModelUnworkedRepairPlan",
    "ModelUnworkedRepairPlanRequest",
    "ModelUnworkedRepairSettings",
]


class ModelUnworkedRepairSettings(BaseModel):
    """The compute node contract's ``unworked_repair``."""

    model_config = _FROZEN

    #: The lane whose MSG rows are notices, and the ``gate=`` cell a notice carries.
    notice_sender: str = Field(min_length=1)
    notice_gate: str = Field(min_length=1)
    #: The notice reasons that get a repair line; every other reason gets none.
    reasons: tuple[str, ...]
    #: The notice reason that says the change conflicts with its base.
    conflict_reason: str = Field(min_length=1)


class ModelUnworkedRepair(BaseModel):
    """One unworked change at one head, with what refuses it."""

    model_config = _FROZEN

    ref: str
    repo: str
    ticket: str
    title: str
    head_sha: str
    head_ref: str
    base: str
    conflicting: bool
    failing: tuple[str, ...] = ()
    ticket_state: str
    criteria: tuple[str, ...] = ()
    lane: str
    #: The notice's ``reason=`` and ``handoff-lane=`` cells.
    reason: str
    handoff_lane: str


class ModelUnworkedRepairPlanRequest(BaseModel):
    """Everything the decision reads; the caller has done the reading."""

    model_config = _FROZEN

    #: Ledger rows; every row that is not a notice is passed over.
    notices: tuple[str, ...]
    #: The pull request watcher's records by ``repo#number``.
    changes: dict[str, dict[str, Any]]
    operator_login: str = Field(min_length=1)
    operator_assignee: str = Field(min_length=1)
    issues: tuple[dict[str, Any], ...]
    settings: ModelUnworkedRepairSettings
    #: Tickets a CLAIM with no TERMINAL after it names.
    #: The tickets a live CLAIM names, and as ``repo#n`` in lower case each change a live CLAIM of any starter holds
    #: (OMN-28580).
    claimed_tickets: tuple[str, ...] = ()
    #: Every lane name the queue holds, in any state.
    queued_lanes: tuple[str, ...] = ()
    #: The pull request cells of the lines still waiting to be placed.
    waiting_changes: tuple[str, ...] = ()


class ModelUnworkedRepairPlan(BaseModel):
    """The repairs to declare, oldest notice first."""

    model_config = _FROZEN

    repairs: tuple[ModelUnworkedRepair, ...] = ()
    #: Noticed changes that give no line, counted by reason.
    skipped: dict[str, int] = Field(default_factory=dict)
