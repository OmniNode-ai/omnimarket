# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How long a lab unit's caller may wait for a place: the stored ceiling and the caller's question (OMN-28708)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_lab_pool_place import ModelPlacement
from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitWaitExit,
    EnumLabUnitWaitStep,
)


class ModelLabUnitWaitSetting(BaseModel):
    """The settings store's longest wait, in whole seconds. No default: an unread or absent value means no waiting."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    lab_unit_longest_wait_seconds: int = Field(strict=True)


class ModelLabUnitPlaceRequest(BaseModel):
    """What the caller of one unit asked of the wait, and the needs no wait message may name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_asked: int | None
    dry_run: bool
    need_tools: tuple[str, ...]


class ModelLabUnitPlaceOutcome(BaseModel):
    """The last placement and the rule's words on it. Only ``send`` sends the unit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    placement: ModelPlacement
    step: EnumLabUnitWaitStep
    exit_word: EnumLabUnitWaitExit


__all__ = [
    "ModelLabUnitPlaceOutcome",
    "ModelLabUnitPlaceRequest",
    "ModelLabUnitWaitSetting",
]
