# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk drill: three faults made on purpose, and what the alarm did with each (OMN-28174)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDiskDrillSettings(BaseModel):
    """The contract's ``disk_drill`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    size_mib: int = Field(gt=0, le=1024)
    #: The free space floor of the drill's own volume; the full-volume fault leaves less than this free.
    floor_mib: int = Field(gt=0)
    state_folder: str = Field(min_length=1)
    unit_folder: str = Field(min_length=1)
    command_timeout_seconds: int = Field(gt=0)


class ModelDiskDrillStep(BaseModel):
    """One fault. It was noticed when a run named it, wrote its ledger row and posted it to the alert channel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fault: str = Field(min_length=1)
    key: str = Field(min_length=1)
    raised: bool
    written: bool
    posted: bool
    note: str = ""

    @property
    def noticed(self) -> bool:
        return self.raised and self.written and self.posted


class ModelDiskDrillResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    steps: tuple[ModelDiskDrillStep, ...]
    #: Nothing of the drill was left as a fault after its repair.
    cleared: bool

    @property
    def passed(self) -> bool:
        return self.cleared and all(step.noticed for step in self.steps)


__all__ = ["ModelDiskDrillResult", "ModelDiskDrillSettings", "ModelDiskDrillStep"]
