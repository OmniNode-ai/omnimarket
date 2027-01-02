# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the ready limit reads of a change, and what one pass answers (OMN-27100)."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from omnimarket.models.landing_priority import ModelLandingPriority

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ModelReadyChange(BaseModel):
    """One open pull request, as the PR watcher last read it."""

    model_config = _FROZEN

    number: int = Field(gt=0)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    title: str
    body: str = ""
    author: str
    draft: bool
    labels: tuple[str, ...] = ()
    created_at: AwareDatetime
    queued: bool = False
    conflicted: bool = False
    merge_state: str | None = Field(
        default=None,
        description="How the watcher read the merge with the base; None when not read.",
    )
    check_runs: tuple[tuple[str | None, ...], ...] = Field(
        default=(), description="The head's check runs: name, status, conclusion, when."
    )
    accepted: bool | None = Field(
        default=None,
        description="A second lane accepted every criterion the contract at the head delivers; None when not read.",
    )
    unaccepted: tuple[str, ...] = Field(
        default=(),
        description="Bindings the change adds that no second lane accepted.",
    )
    red_checks: int = Field(default=0, ge=0)
    pending_checks: int = Field(default=0, ge=0)
    total_checks: int = Field(default=0, ge=0)
    checks_read: bool = Field(
        default=True, description="False when the checks were not read at this head."
    )
    holds: tuple[str, ...] = Field(default=(), description="Ledger holds in force.")


class ModelTicketParents(BaseModel):
    """Each read ticket's parent (None at the top of a tree) and each unread ticket's reason."""

    model_config = _FROZEN

    parents: dict[str, str | None] = Field(default_factory=dict)
    unread: dict[str, str] = Field(default_factory=dict)


ReadyMove = Literal["draft", "return", "unlabel", "label", "keep", "wait", "leave"]

#: One change named by hand: its repository and its number.
NamedChange = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]+#[1-9][0-9]*$")
]


class ModelReadyRow(BaseModel):
    """What one change gets, in rank order, and why."""

    model_config = _FROZEN

    number: int
    head_sha: str
    priority_class: str | None = Field(description="None when its ticket was unread.")
    move: ReadyMove
    why: str
    labelled: bool = Field(
        default=True, description="False when the draft does not carry the label yet."
    )


class ModelReadyPlan(BaseModel):
    """One repository's moves."""

    model_config = _FROZEN

    repository: str
    limit: int
    ready_before: int
    ready_after: int
    rows: tuple[ModelReadyRow, ...]

    def moved(self, move: ReadyMove) -> tuple[ModelReadyRow, ...]:
        return tuple(r for r in self.rows if r.move == move)


class ModelReadyLimitRequest(BaseModel):
    """One pass. With ``settings`` the pass uses that document and never writes."""

    model_config = _FROZEN

    correlation_id: UUID
    settings: ModelLandingPriority | None = None
    shadow: bool = Field(
        default=False, description="Decide and report only, whatever the store says."
    )
    label_drafts: tuple[NamedChange, ...] = Field(
        default=(),
        description="The install step: instead of the pass, give the label once to these drafts of ours.",
    )


class ModelReadyWrite(BaseModel):
    """One change's write and how it ended."""

    model_config = _FROZEN

    repository: str
    number: int
    move: ReadyMove
    done: bool
    detail: str = ""


class ModelReadyLimitResult(BaseModel):
    """The plans and the writes. ``unread`` names the read that failed: nothing was changed."""

    model_config = _FROZEN

    correlation_id: UUID
    acted: bool = False
    unread: str = ""
    plans: tuple[ModelReadyPlan, ...] = ()
    writes: tuple[ModelReadyWrite, ...] = ()


__all__ = [
    "ModelReadyChange",
    "ModelReadyLimitRequest",
    "ModelReadyLimitResult",
    "ModelReadyPlan",
    "ModelReadyRow",
    "ModelReadyWrite",
    "ModelTicketParents",
    "ReadyMove",
]
