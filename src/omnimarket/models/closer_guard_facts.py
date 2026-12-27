# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts the carried closer refusals are decided on (OMN-28270).

Every field a rule reads is optional and ``None`` means it was not read, which holds.
An empty tuple is a reading that found nothing; it is never the default.

Who supplies each one:

* ``excluded_ticket_ids``: the caller's standing exclusion list (the run's orchestrator).
* ``children``, ``description``, ``attachment_urls``, ``state_history``,
  ``closer_actor_id``: the read operation of ``node_linear_ticket_write_effect``.
* ``pull_requests``: the PR watcher state and the default-branch merge subjects, read as
  ``node_dod_closeout_sweep_compute``'s PR row sources read them.
* ``reopened_verdict``: the ``node_projection_dod_verdict`` run the reopened Done rested on.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelCloserChild(BaseModel):
    """One child ticket and the type of the state it is in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(min_length=1)
    state_type: str = Field(description="Linear state type; empty reads as unread.")


class ModelCloserStateChange(BaseModel):
    """One state transition of the ticket."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    from_type: str
    to_type: str
    actor_id: str = Field(
        default="", description="Empty when an integration wrote the change."
    )


class ModelCloserPrState(BaseModel):
    """One pull request's state as it was read; a PR that was not read has no row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    number: int = Field(ge=1)
    state: Literal["open", "closed", "merged"]
    merged_at: str = Field(default="", description="ISO-8601; empty when not read.")


class ModelCloserVerdictCounts(BaseModel):
    """The counters of one verification run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_checks: int = Field(ge=0)
    verified_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    non_probative_count: int = Field(ge=0)
    behavior_proving_count: int = Field(ge=0)


class ModelCloserGuardFacts(BaseModel):
    """What was read about one ticket before a Done is decided."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    excluded_ticket_ids: tuple[str, ...] | None = None
    children: tuple[ModelCloserChild, ...] | None = None
    description: str | None = None
    attachment_urls: tuple[str, ...] | None = None
    pull_requests: tuple[ModelCloserPrState, ...] | None = None
    state_history: tuple[ModelCloserStateChange, ...] | None = None
    closer_actor_id: str = Field(
        default="", description="The actor the closer's own ticket writes carry."
    )
    reopened_verdict: ModelCloserVerdictCounts | None = None
