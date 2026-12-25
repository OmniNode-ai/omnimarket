# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cap on live PR polish worker processes and the typed refusal at it (OMN-27589)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPolishDispatchSettings(BaseModel):
    """The settings in force: the node contract's default with the settings store's override."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_live_workers: int = Field(ge=0)


class ModelPolishDispatchSettingsOverride(BaseModel):
    """The ``pr_polish_dispatch`` settings document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_live_workers: int | None = Field(default=None, ge=0)


class ModelPolishDispatchRefused(BaseModel):
    """A worker that was not started because the cap was already reached."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    pr_number: int
    cap: int = Field(ge=0)
    live_workers: int = Field(ge=0)

    def describe(self) -> str:
        return (
            f"skipped: polish worker cap {self.cap} reached "
            f"({self.live_workers} live) for {self.repo}#{self.pr_number}"
        )


__all__ = [
    "ModelPolishDispatchRefused",
    "ModelPolishDispatchSettings",
    "ModelPolishDispatchSettingsOverride",
]
