# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Open red or conflicting pull requests as a source of queue lines: what is read and what is chosen (OMN-28003 AC10)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "ModelOpenChange",
    "ModelOpenChangePlan",
    "ModelOpenChangePlanRequest",
    "ModelOpenChangeSettings",
]


class ModelOpenChangeSettings(BaseModel):
    """The contract's ``open_changes``."""

    model_config = _FROZEN

    #: The order of work: groups of words matched in a change's or its ticket's title, first group first.
    order_terms: tuple[tuple[str, ...], ...]


class ModelOpenChange(BaseModel):
    """One open pull request of ours that needs a worker, with the ticket it names."""

    model_config = _FROZEN

    ref: str
    repo: str
    ticket: str
    title: str
    head_sha: str
    head_ref: str
    base: str
    conflicting: bool
    #: Names of the checks that failed at this head; a cancelled check is not one.
    failing: tuple[str, ...] = ()
    ticket_state: str
    #: The ticket's checkbox criterion lines.
    criteria: tuple[str, ...] = ()
    lane: str


class ModelOpenChangePlanRequest(BaseModel):
    """Everything the choice reads; the runtime has done the reading."""

    model_config = _FROZEN

    #: The pull request watcher's records by ``repo#number``.
    changes: dict[str, dict[str, Any]]
    #: The login whose changes, with the bots', are ours.
    operator_login: str = Field(min_length=1)
    #: The ticket assignee id of the operator; a ticket assigned to anyone else is a collaborator's.
    operator_assignee: str = Field(min_length=1)
    issues: tuple[dict[str, Any], ...]
    order_terms: tuple[tuple[str, ...], ...]
    #: Tickets a CLAIM with no TERMINAL after it names.
    #: The tickets a live CLAIM names, and as ``repo#n`` in lower case each change a live CLAIM of any starter holds
    #: (OMN-28580).
    claimed_tickets: tuple[str, ...] = ()
    #: Every lane name the queue holds, in any state.
    queued_lanes: tuple[str, ...] = ()
    #: The pull request cells and tickets of the lines still waiting to be placed.
    waiting_changes: tuple[str, ...] = ()
    waiting_tickets: tuple[str, ...] = ()


class ModelOpenChangePlan(BaseModel):
    """The changes to make lines from, in the order of work."""

    model_config = _FROZEN

    candidates: tuple[ModelOpenChange, ...] = ()
    #: Red or conflicting changes of ours that give no line, counted by reason.
    skipped: dict[str, int] = Field(default_factory=dict)
