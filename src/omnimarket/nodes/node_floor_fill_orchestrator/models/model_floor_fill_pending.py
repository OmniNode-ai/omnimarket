# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A snapshot of open queue keys and their declared ranks."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelFloorFillPendingRequest(BaseModel):
    """Open keys in their original queue order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: tuple[str, ...]


class ModelFloorFillPending(BaseModel):
    """Keys in stable priority order. A missing priority follows every declared rank."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ranks: dict[str, int | None]


__all__ = ["ModelFloorFillPending", "ModelFloorFillPendingRequest"]
