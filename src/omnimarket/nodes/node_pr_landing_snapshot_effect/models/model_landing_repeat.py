# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The long running form of the landing passes (OMN-28101): its declared passes, stored limits and reports."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelLandingRepeatLimits(BaseModel):
    """The settings store record the contract's ``repeat.limits_record`` names. No key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_interval_seconds: int = Field(ge=1, description="The time between two slots.")
    slot_offset_seconds: int = Field(
        ge=0,
        description="Where a slot starts inside its interval, counted from the Unix epoch.",
    )
    watcher_facts_limit_seconds: int = Field(
        ge=1,
        description="How long the watcher facts pass may run, from the start of its program.",
    )
    snapshot_limit_seconds: int = Field(
        ge=1,
        description="How long the snapshot pass may run, from the start of its program.",
    )
    stop_grace_seconds: int = Field(
        ge=1,
        description="How long a pass told to stop may take before it is killed.",
    )

    @model_validator(mode="after")
    def _offset_inside_the_interval(self) -> ModelLandingRepeatLimits:
        if self.slot_offset_seconds >= self.slot_interval_seconds:
            raise ValueError("slot_offset_seconds must be below slot_interval_seconds")
        return self


class ModelLandingRepeatPass(BaseModel):
    """One pass of a slot, as the contract declares it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    module: str = Field(min_length=1, description="Run as ``python -m <module>``.")
    state_name: str = Field(
        min_length=1,
        description="The pass's evidence directory under the state directory.",
    )
    limit_key: str = Field(
        min_length=1,
        description="The key of the stored limits that bounds this pass.",
    )


class ModelLandingRepeatDeclaration(BaseModel):
    """The contract's ``repeat`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    limits_record: str = Field(min_length=1)
    state_name: str = Field(
        min_length=1,
        description="The loop's own evidence directory under the state directory.",
    )
    passes: tuple[ModelLandingRepeatPass, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _every_limit_key_is_stored(self) -> ModelLandingRepeatDeclaration:
        unknown = [
            item.limit_key
            for item in self.passes
            if item.limit_key not in ModelLandingRepeatLimits.model_fields
        ]
        if unknown:
            raise ValueError(f"no stored limit is named {', '.join(unknown)}")
        return self


class ModelLandingPassOutcome(BaseModel):
    """How one pass of a slot ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    exit_code: int
    over_limit: bool = False


class ModelLandingSlotReport(BaseModel):
    """One slot: the passes it ran, and the slots before it that never ran."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot: datetime
    missed_count: int = Field(
        default=0,
        ge=0,
        description="The slots before this one that never ran.",
    )
    first_missed: datetime | None = None
    last_missed: datetime | None = None
    passes: tuple[ModelLandingPassOutcome, ...] = ()


class ModelLandingRepeatRequest(BaseModel):
    """Run the declared passes once per slot until stopped."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state_dir: str = Field(min_length=1)
    max_slots: int | None = Field(
        default=None,
        ge=1,
        description="Stop after this many slots; absent, run until the process is stopped.",
    )


class EnumLandingRepeatStatus(StrEnum):
    COMPLETED = "completed"
    REFUSED = "limits_refused"


class ModelLandingRepeatResult(BaseModel):
    """A run that ended: its slot count, or the refusal that ran nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumLandingRepeatStatus
    completed: int = Field(default=0, ge=0, description="The slots run.")
    missed: int = Field(default=0, ge=0, description="The slots that never ran.")
    detail: str = ""


__all__: list[str] = [
    "EnumLandingRepeatStatus",
    "ModelLandingPassOutcome",
    "ModelLandingRepeatDeclaration",
    "ModelLandingRepeatLimits",
    "ModelLandingRepeatPass",
    "ModelLandingRepeatRequest",
    "ModelLandingRepeatResult",
    "ModelLandingSlotReport",
]
