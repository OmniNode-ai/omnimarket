# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order in which one plan of the lane queue looks at its waiting lines."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelQueuePlacesRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Open lines in rank and load order, and the host of each lease this run holds.
    waiting: dict[str, int | None]
    hosts: dict[str, str]
    pool_host: str
    places: int | None
    #: Leased lines that hold no place: each settles by itself before the lines ranked after it.
    extra: frozenset[str] = frozenset()


class ModelQueuePlaces(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    take: tuple[str, ...]
    marked: tuple[str, ...]
    p0_taken: tuple[str, ...]
    #: Each group may start in parallel. Earlier groups settle before the next one starts.
    groups: tuple[tuple[str, ...], ...]


__all__ = ["ModelQueuePlaces", "ModelQueuePlacesRequest"]
