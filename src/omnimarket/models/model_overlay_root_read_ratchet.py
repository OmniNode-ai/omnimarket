# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and verdict of the overlay root read ratchet (OMN-27463)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelOverlayRootReadRatchetRequest(BaseModel):
    """The source files that read a root now, the committed baseline, and the merge base's baseline when known."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readers: tuple[str, ...]
    baseline: tuple[str, ...]
    base_baseline: tuple[str, ...] | None = None


class ModelOverlayRootReadRatchetVerdict(BaseModel):
    """``added`` readers are not in the baseline; ``stale`` baseline paths no longer read; ``grown`` are past the base."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    added: tuple[str, ...] = ()
    stale: tuple[str, ...] = ()
    grown: tuple[str, ...] = ()
