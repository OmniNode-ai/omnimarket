# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The order in which one plan of the lane queue looks at its waiting lines."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_pr_holders import (
    ModelPrHolder,
)


@dataclass
class ModelQueueBook:
    """What one plan knows is held: by live CLAIMs, and by the lines leased, sent or taken."""

    holders: Mapping[str, ModelPrHolder]
    tickets: set[str] = field(default_factory=set)
    #: Request to the line writing to it, and request to the line that is its second lane.
    writing: dict[str, str] = field(default_factory=dict)
    seconding: dict[str, str] = field(default_factory=dict)
    #: Each waiting line a pull request held back: the request and the lane that holds it.
    pr_held: dict[str, str] = field(default_factory=dict)


class ModelQueuePlacesRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Open lines in rank and load order, and the host of each lease this run holds.
    waiting: dict[str, int | None]
    hosts: dict[str, str]
    pool_host: str
    places: int | None


class ModelQueuePlaces(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    take: tuple[str, ...]
    marked: tuple[str, ...]
    p0_taken: tuple[str, ...]
    #: Each group may start in parallel. Earlier groups settle before the next one starts.
    groups: tuple[tuple[str, ...], ...]


__all__ = ["ModelQueueBook", "ModelQueuePlaces", "ModelQueuePlacesRequest"]
