# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the landing PR owner verdict (OMN-27767)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"


class ModelLandingPrOwnerVerdictRequest(BaseModel):
    """One controller tick, as the verdict reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: str = Field(
        pattern=_TS, description="ISO-Z time of the read (the caller's clock)."
    )
    tick_at: str = Field(
        default="",
        description="ISO-Z time the controller wrote the tick; read from tick_line when that is given.",
    )
    tick_line: str = Field(
        default="",
        description="One ticks.jsonl line (ts, pr_reasons, worker_gated, landing_classes.deferred, leases); replaces the fields below.",
    )
    copy_newest_at: str = Field(
        default="",
        description="ISO-Z time of the newest line of the ticks.jsonl copy being read.",
    )
    controller_newest_at: str = Field(
        default="",
        description="ISO-Z time of the newest line of the controller host's ticks.jsonl.",
    )
    pr_reasons: dict[str, str] = Field(
        default_factory=dict, description="The tick's repo#n -> reason word."
    )
    worker_gated: dict[str, str] = Field(
        default_factory=dict,
        description="The tick's repo#n -> named gate holding the PR.",
    )
    deferred: list[str] = Field(
        default_factory=list,
        description="The tick's landing_classes.deferred repo#n list.",
    )
    leases: dict[str, str] = Field(
        default_factory=dict, description="The tick's lease table: repo#n -> lease id."
    )
    prs: list[str] = Field(
        default_factory=list,
        description="The open PRs of the active-work rows; empty reads every PR the tick names.",
    )
    max_age_seconds: int = Field(default=600, ge=1)
    controller_tick_at: str | None = Field(
        default=None,
        pattern=_TS,
        description="ISO-Z time of the newest tick on the controller host; a copy older than it is refused.",
    )


class ModelLandingPrOwnerVerdictRow(BaseModel):
    """One owner cell and one action cell for one PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str
    reason: str
    owner: str
    action: str
    detail: str = ""


class ModelLandingPrOwnerVerdictResult(BaseModel):
    """The verdict, or the refusal of a tick that is too old."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["read", "stale"]
    age_seconds: int
    refusal: str = ""
    rows: list[ModelLandingPrOwnerVerdictRow] = Field(default_factory=list)
