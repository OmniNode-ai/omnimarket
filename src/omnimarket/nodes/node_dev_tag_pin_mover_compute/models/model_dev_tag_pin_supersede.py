# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed I/O for the pin-update supersede rule (OMN-25728).

RULING 2026-12-02T12:26:10Z: exactly one open pin update per consumer per
package set; an older open pin update is closed as superseded with a comment
naming its successor; while a stack of producer changes is still landing the
pin update is held and moves once the stack settles.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ModelOpenPinPr(BaseModel):
    """One open pull request that moves pins, with the version each pin names."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    head_ref: str
    packages: dict[str, str] = Field(
        default_factory=dict,
        description="distribution -> version the pull request pins it to, e.g. omnibase-infra -> 0.38.91",
    )


class EnumPinSupersedeVerdict(StrEnum):
    """What the rule decided for the whole set of open pin updates."""

    SUPERSEDE = "supersede"
    NOTHING_OPEN = "nothing_open"
    HELD = "held"


class ModelPinSupersedeRequest(BaseModel):
    """The successor, the other open pin updates, and how settled the producers are."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    consumer: str
    successor: ModelOpenPinPr
    open_prs: tuple[ModelOpenPinPr, ...] = ()
    newest_producer_tag_age_seconds: int | None = Field(
        default=None,
        description="seconds since the newest dev tag of any producer; None when unread",
    )
    settle_seconds: int = 900


class ModelPinSupersedeClose(BaseModel):
    """One older pin update to close, with the comment that names its successor."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    comment: str


class ModelPinSupersedeKept(BaseModel):
    """An open pin update the rule left alone, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    reason: str


class ModelPinSupersedeResult(BaseModel):
    """The closes to perform and the open pin updates that stay."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumPinSupersedeVerdict
    closes: tuple[ModelPinSupersedeClose, ...] = ()
    kept: tuple[ModelPinSupersedeKept, ...] = ()
    detail: str = ""
