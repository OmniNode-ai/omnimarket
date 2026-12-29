# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order in which one plan of the lane queue looks at its waiting lines."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelQueuePlacesRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The waiting lines, P0 ones first, each group in load order.
    waiting: tuple[str, ...]
    marked: tuple[str, ...]
    #: The lines this run already holds a lease on.
    take: tuple[str, ...]
    #: The stored count of ordinary places; None is none.
    places: int | None


class ModelQueuePlaces(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Each line to look at, with whether this look is for an ordinary place; a line is in both passes.
    turns: tuple[tuple[str, bool], ...]
    #: The held lines that already fill an ordinary place.
    ahead: tuple[str, ...]


__all__ = ["ModelQueuePlaces", "ModelQueuePlacesRequest"]
