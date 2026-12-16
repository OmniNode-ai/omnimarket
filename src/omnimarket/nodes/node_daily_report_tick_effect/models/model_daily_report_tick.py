# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one daily better-than-yesterday report tick (OMN-27562)."""

from pydantic import BaseModel, ConfigDict, Field


class ModelDailyReportTickRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_root: str
    now: str | None = Field(
        default=None,
        description="UTC timestamp YYYY-MM-DDTHH:MM:SSZ used instead of the clock.",
    )
    dry_run: bool = False
    backfill_days: int = Field(default=3, ge=0, le=31)
    reports_dir: str | None = None


class ModelDailyReportTickResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: str = "success"
    state: str
    exit_code: int
    date: str = ""
    written: list[str] = Field(default_factory=list)
    log_line: str = ""
    error_message: str = ""
    report_text: str = ""
