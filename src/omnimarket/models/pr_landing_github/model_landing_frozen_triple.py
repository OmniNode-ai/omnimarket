# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The base and head a landing decision was made on, checked again before the write (OMN-28008)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingFrozenTriple(BaseModel):
    """(base_ref, base_sha, head_sha) as one read saw them.

    A member that was not frozen (None) is not compared. A frozen member the live read cannot
    give is a moved member: an unread base never passes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_ref: str | None = Field(default=None, min_length=1)
    base_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")

    def moved_members(
        self, base_ref: str | None, base_sha: str | None, head_sha: str | None
    ) -> tuple[str, ...]:
        """The names of the frozen members that differ from the live read."""
        pairs = (
            ("base_ref", self.base_ref, base_ref),
            ("base_sha", self.base_sha, base_sha),
            ("head_sha", self.head_sha, head_sha),
        )
        return tuple(n for n, was, now in pairs if was is not None and was != now)


__all__: list[str] = ["ModelLandingFrozenTriple"]
