# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and verdict of the overlay root read ratchet (OMN-27463)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelOverlayRootReadRatchetRequest(BaseModel):
    """The source files that read a root now, the committed ceiling, and the merge base's ceiling when known."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readers: tuple[str, ...]
    ceiling: int
    base_ceiling: int | None = None


class ModelOverlayRootReadRatchetVerdict(BaseModel):
    """``added`` readers are above the ceiling; ``stale`` is the ceiling above the count; ``grown`` is past the base."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    count: int
    added: int = 0
    stale: int = 0
    grown: int = 0
