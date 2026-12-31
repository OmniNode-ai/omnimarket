# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one host's disks did on one day, and the lab's verdict on that day (OMN-28174)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelDiskDayRules(BaseModel):
    """The contract's ``disk_day`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: A host read less often than this on a day was not watched that day.
    min_readings: int = Field(gt=0)
    #: The week is green after this many green days in a row.
    week_days: int = Field(gt=0)
    keep_days: int = Field(gt=0)
    settle_minutes: int = Field(ge=0)


class ModelDiskDay(BaseModel):
    """One host's day, as its own watermark runs noted it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readings: int = 0
    #: The highest use of each volume in percent, and the volumes that were past their mark at any reading.
    worst: dict[str, float] = Field(default_factory=dict)
    past_mark: tuple[str, ...] = ()
    #: The scheduled cleanup units, those that ended a run well, and those that a reading found dead.
    units: tuple[str, ...] = ()
    good_units: tuple[str, ...] = ()
    dead_units: tuple[str, ...] = ()


class ModelDiskDays(BaseModel):
    """The file a host keeps beside its reading: its last days, and the last run of each cleanup unit it has counted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    days: dict[str, ModelDiskDay] = Field(default_factory=dict)
    #: InvocationID by unit; None before the first reading, whose last runs belong to earlier days.
    seen: dict[str, str] | None = None


class ModelDiskDayVerdict(BaseModel):
    """Whether the lab's disks were fine on one day. The reasons are empty exactly when it is green."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    day: str
    reasons: tuple[str, ...] = ()
    #: Green days in a row up to and with this one, and whether they make the declared week.
    days_green: int = 0
    week_green: bool = False

    @property
    def green(self) -> bool:
        return not self.reasons


class ModelDiskDayReceipt(BaseModel):
    """The cells of the append command's printed receipt that a day verdict's journal line reports (OMN-28695)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: str | None = None
    request_id: str | None = None
    reused_request_id: str | None = None
    ledger_seq: int | None = None


__all__ = [
    "ModelDiskDay",
    "ModelDiskDayReceipt",
    "ModelDiskDayRules",
    "ModelDiskDayVerdict",
    "ModelDiskDays",
]
