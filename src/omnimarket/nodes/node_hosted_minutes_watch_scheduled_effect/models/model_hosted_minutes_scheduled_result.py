# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run line of one scheduled watch: what the job read and whether it alerted."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict


class ModelHostedMinutesScheduledResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    day: date
    private_month_minutes: float
    limit_minutes: int
    percent_used: float
    alert: str
    ledger_written: bool
    overdue: bool
    run_line: str
