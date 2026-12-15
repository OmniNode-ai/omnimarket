# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and verdict of the overlay root read ratchet (OMN-27463)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelOverlayRootReadRatchetRequest(BaseModel):
    """The count of source files that read a root now, the committed ceiling, and the merge base's ceiling when known."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    count: int
    ceiling: int
    base_ceiling: int | None = None


class ModelOverlayRootReadRatchetVerdict(BaseModel):
    """``over``: count above the ceiling; ``slack``: count below it (lower the ceiling); ``raised``: past the base's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    count: int
    ceiling: int
    over: bool = False
    slack: bool = False
    raised: bool = False
