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


class ModelDailyReportCheckRequestSend(BaseModel):
    """The report the tick sends to the daily report check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(min_length=1, description="Today's report text.")


class ModelDailyReportCheckCommand(BaseModel):
    """The command payload, in the check node's request shape.

    The tick reads no customer-path step scores, so both step lists are empty and the check reads them as unread.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    today_steps: tuple[dict[str, str], ...] = ()
    yesterday_steps: tuple[dict[str, str], ...] = ()


class ModelDailyReportCheckSendResult(BaseModel):
    """Whether the bus accepted the command, the topic and the event id, or the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    topic: str
    event_id: str = ""
    reason: str = ""
