# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request to, and the answer of, the placement door's read-only brief and fix-site check (OMN-27841)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: The exit code the program answers with for each verdict.
VERDICT_EXIT: dict[str, int] = {"clear": 0, "refused": 2, "unknown": 3}


class ModelPlacementCheckLimit(BaseModel):
    """The store holds the only value; no contract, code or environment carries a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The longest one run of the program may take, in seconds.
    time_limit_seconds: int = Field(ge=1)


class ModelPlacementRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str = Field(min_length=1)
    message: str = Field(min_length=1)


class ModelPlacementUnknown(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str = Field(min_length=1)
    missing: str = Field(min_length=1)


class ModelPlacementReply(BaseModel):
    """One JSON answer of the program; a field it does not name is an answer that cannot be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Literal["clear", "refused", "unknown"]
    refusals: tuple[ModelPlacementRefusal, ...]
    unknowns: tuple[ModelPlacementUnknown, ...]
    warnings: tuple[str, ...] = ()

    def agrees_with(self, exit_code: int) -> bool:
        """Whether the exit code, the verdict and the lists say the same thing."""
        if VERDICT_EXIT[self.verdict] != exit_code:
            return False
        if self.verdict == "refused":
            return bool(self.refusals)
        if self.verdict == "unknown":
            return bool(self.unknowns) and not self.refusals
        return not (self.refusals or self.unknowns)


class ModelPlacementCheckLine(BaseModel):
    """One queue line as the runner will be handed it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    repo: str
    pr: str
    brief: str


class ModelPlacementCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[ModelPlacementCheckLine, ...]


class ModelPlacementCheckResult(BaseModel):
    """Lines the program refused, and lines it could not judge with the facts it missed; every other line is clear."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refused: dict[str, str] = Field(default_factory=dict)
    unknown: dict[str, tuple[ModelPlacementUnknown, ...]] = Field(default_factory=dict)
    #: What more is known of a line's trouble than the missing fact, which stays the same from load to load.
    detail: dict[str, str] = Field(default_factory=dict)


class ModelPlacementLineNote(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    reason: str


class ModelPlacementLook(BaseModel):
    """What one load says of its placement look: how many lines it asked about and which it could not judge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    looked: int = Field(default=0, ge=0)
    unknown: tuple[ModelPlacementLineNote, ...] = ()
    #: Lines by missing fact; one line counts once under each fact it missed.
    unknown_by_missing: dict[str, int] = Field(default_factory=dict)
    #: Why no line was looked at, else empty.
    off: str = ""


__all__ = [
    "VERDICT_EXIT",
    "ModelPlacementCheckLimit",
    "ModelPlacementCheckLine",
    "ModelPlacementCheckRequest",
    "ModelPlacementCheckResult",
    "ModelPlacementLineNote",
    "ModelPlacementLook",
    "ModelPlacementRefusal",
    "ModelPlacementReply",
    "ModelPlacementUnknown",
]
