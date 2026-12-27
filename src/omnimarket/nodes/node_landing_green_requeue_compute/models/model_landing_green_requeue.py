# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the re-enqueue of a green head the merge queue dropped."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelGreenRequeueLive(BaseModel):
    """One pull request's live read, as far as the green requeue needs it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str = ""
    state: str = "OPEN"
    rollup: str = ""
    mergeable: str = ""
    merge_state: str = ""
    queued: bool = False
    queue_rejected: bool = False
    queue_ejected_at: str = ""
    queue_failed_test: str = Field(
        default="",
        description="The first failed test id of the merge group that dropped this head; empty when unread.",
    )
    queue_group_ahead: tuple[str, ...] = Field(
        default=(),
        description="The pull requests ahead of this one in the merge group that dropped it, keyed like the live reads; empty when unread.",
    )
    base_blocked: dict[str, Any] | None = None
    queue_transient: dict[str, Any] | None = None


class ModelLandingGreenRequeueRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    live: dict[str, ModelGreenRequeueLive | None]
    now: str = Field(description="The tick's stamp, %Y-%m-%dT%H:%M:%SZ.")
    green: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="The stored green_requeue marks."
    )
    transient: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="The stored queue_transient marks."
    )


class ModelGreenRequeueFixWorker(BaseModel):
    """A head the merge queue dropped twice on the same first failed test: it goes to a fix worker."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head: str
    failed_test: str
    removals: tuple[str, str] = Field(description="The two removal times, first first.")
    brief: str = Field(description="The lines the fix worker's brief carries.")


class ModelLandingGreenRequeueResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    green: dict[str, dict[str, Any]]
    green_readmit: frozenset[str]
    transient: dict[str, dict[str, Any]]
    transient_readmit: frozenset[str]
    rows: tuple[dict[str, Any], ...]
    fix_worker: dict[str, ModelGreenRequeueFixWorker] = Field(
        default_factory=dict,
        description="Heads owed a fix worker: never re-admitted and never gated as a spent green head.",
    )
