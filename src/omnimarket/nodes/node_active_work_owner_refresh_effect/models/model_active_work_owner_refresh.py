# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the active-work owner refresh (OMN-27723)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_TS = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"


class ModelActiveWorkOwnerRefreshRequest(BaseModel):
    """The tracker text, one controller tick line and the open pull requests."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tracker_text: str
    tick_line: str = Field(description="The newest line of ticks.jsonl.")
    now: str = Field(pattern=_TS, description="ISO-Z time of the read.")
    open_prs: frozenset[str] = Field(description="Open pull requests as repo#number.")
    controller_tick_at: str | None = Field(
        default=None,
        pattern=_TS,
        description="ISO-Z time of the newest tick on the controller host; an older tick is refused.",
    )


class ModelActiveWorkVerdictCommand(BaseModel):
    """The verdict command for one row, as it goes on the wire."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: str = Field(pattern=_TS)
    tick_line: str
    prs: list[str]
    controller_tick_at: str | None = Field(default=None, pattern=_TS)


class ModelVerdictRowReply(BaseModel):
    """The cells of one PR as the verdict node answers them."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    pr: str
    owner: str
    action: str


class ModelVerdictReply(BaseModel):
    """The verdict node's answer, read at the wire."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: Literal["read", "stale"]
    refusal: str = ""
    rows: tuple[ModelVerdictRowReply, ...] = ()


class ModelActiveWorkOwnerRefreshResult(BaseModel):
    """The rewritten tracker and what was and was not written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["written", "partial", "refused", "nothing_to_read"]
    tracker_text: str
    commands_sent: int
    written_rows: list[str] = Field(default_factory=list)
    refusals: list[str] = Field(default_factory=list)
