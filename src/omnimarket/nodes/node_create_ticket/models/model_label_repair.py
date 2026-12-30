# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and plan models for label repair."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabelRepairRequest(BaseModel):
    """A description whose repeated labels may need repair."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    description: str
    pinned_hashes: frozenset[str] = frozenset()


class ModelLabelRepairPlan(BaseModel):
    """What a repair pass may remove, and what it must leave alone."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    remove: tuple[str, ...] = Field(default=())
    replace: tuple[tuple[str, str], ...] = Field(default=())
    differing: tuple[str, ...] = Field(default=())
    held: tuple[str, ...] = Field(default=())
    falsifier_differs: tuple[str, ...] = Field(default=())
