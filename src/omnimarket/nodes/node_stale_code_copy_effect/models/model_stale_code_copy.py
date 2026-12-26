# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the stale code copy check and the unpack guard."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelCodeCopy(BaseModel):
    """One code copy as read; behind is None when it could not be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    branch: str = ""
    behind: int | None = None
    oldest_age_s: float | None = None
    error: str = ""


class ModelCopyLimits(BaseModel):
    """The check's numbers; the contract's ``runtime`` block declares them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stale_after_seconds: float = Field(gt=0)
    #: A git that is writing a ref holds its lock for moments; younger is not reported.
    lock_settle_seconds: float = Field(ge=0)
    #: The bound on each git or lsof read.
    git_timeout_seconds: float = Field(gt=0)
    #: A destination holding more entries than this is refused: not all were judged.
    max_scanned_entries: int = Field(gt=0)


class ModelStaleCodeCopyRequest(BaseModel):
    """``check`` names each stale copy; ``guard_unpack`` judges one unpack destination."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["check", "guard_unpack"] = "check"
    #: The directory that holds the canonical clones; itself read when it is a clone.
    registry_root: str = Field(min_length=1)
    limits: ModelCopyLimits
    #: Further clones whose nested clones are code copies too.
    extra_roots: tuple[str, ...] = ()
    destination: str = ""

    @model_validator(mode="after")
    def _destination_only_for_the_guard(self) -> ModelStaleCodeCopyRequest:
        if (self.operation == "guard_unpack") != bool(self.destination):
            raise ValueError("destination is required by guard_unpack and only by it")
        return self


class ModelStaleCodeCopyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    copies: tuple[ModelCodeCopy, ...] = ()
    lines: tuple[str, ...] = ()
    refused: bool = False
    reason: str = ""


__all__ = [
    "ModelCodeCopy",
    "ModelCopyLimits",
    "ModelStaleCodeCopyRequest",
    "ModelStaleCodeCopyResult",
]
