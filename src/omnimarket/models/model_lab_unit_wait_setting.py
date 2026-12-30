# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How long a lab unit's caller may wait for a place: the stored ceiling and the caller's question (OMN-28708)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, JsonValue

from omnimarket.models.model_lab_pool_place import ModelPlacement
from omnimarket.models.model_lab_unit_wait import (
    EnumLabUnitWaitExit,
    EnumLabUnitWaitStep,
)
from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitReceipt


class ModelLabUnitWaitSetting(BaseModel):
    """The raw stored field. Its presence distinguishes an explicit null from a missing field."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    lab_unit_longest_wait_seconds: JsonValue = None


class ModelLabUnitPlaceRequest(BaseModel):
    """What the caller of one unit asked of the wait, and the needs no wait message may name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wait_asked: int | None
    dry_run: bool
    need_tools: tuple[str, ...]


class ModelLabUnitPlaceOutcome(BaseModel):
    """The last placement, the rule's words on it and, after a ``send``, the unit's answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    placement: ModelPlacement
    step: EnumLabUnitWaitStep
    exit_word: EnumLabUnitWaitExit
    #: The answer of the sent unit, None when nothing was sent.
    receipt: ModelLabWorkUnitReceipt | None = None


__all__ = [
    "ModelLabUnitPlaceOutcome",
    "ModelLabUnitPlaceRequest",
    "ModelLabUnitWaitSetting",
]
