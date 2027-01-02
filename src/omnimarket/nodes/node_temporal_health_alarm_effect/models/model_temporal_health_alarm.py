# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three facts the Temporal health alarm reads, its settings, its request and its result."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.lab_alarm_delivery import EnumDeliveryCondition


class ModelScheduleRuns(BaseModel):
    """The statuses of one schedule's newest closed runs, newest first."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedule_id: str
    statuses: tuple[str, ...] = ()


class ModelTemporalHealthFacts(BaseModel):
    """One reading of the server and the worker's task queue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_at: datetime
    server_answers: bool
    worker_polling: bool
    newest_poll_at: datetime | None = None
    detail: str = ""
    schedule_runs: tuple[ModelScheduleRuns, ...] = ()
    unread_schedules: tuple[str, ...] = ()
    # None: not read (no command declared, or the command could not reach the environment).
    environment_imports: bool | None = None


class ModelTemporalHealthSettings(BaseModel):
    """The contract's ``config`` block: names, bounds and the owner line of an alarm row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm: str = "temporal-down"
    poll_stale_after_s: int = Field(default=600, gt=0)
    row_lane: str = "temporal-health-alarm"
    row_actor: str = "script:temporal-health-alarm"
    row_ticket: str = ""
    alarm_owner: str = ""
    alarm_owner_line: str = ""
    temporal_cli: str = "temporal"
    address: str = "127.0.0.1:7233"
    namespace: str = "default"
    task_queue: str = ""
    cli_timeout_s: float = Field(default=20.0, gt=0)
    # The argv that imports in the watched shared environment; empty reads nothing.
    environment_import_command: tuple[str, ...] = ()
    schedules: tuple[str, ...] = ()
    # The bus lane the alert-channel requests are published on; empty sends none. The value is the contract's.
    notice_bus_lane: str = ""
    notice_timeout_s: float | None = Field(default=None, gt=0)


class ModelTemporalHealthAlarmRequest(BaseModel):
    """A tick: the facts read now, the host they were read on and the episode state directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: ModelTemporalHealthFacts
    host: str
    state_dir: Path


class ModelScheduleAlarmRow(BaseModel):
    """One alarm or recovery row of one schedule's runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schedule_id: str
    row_kind: Literal["alarm", "recovery"]
    row: str
    outcome: Literal["appended", "unappended"]
    episode: str
    error: str = ""


class ModelAlarmNotice(BaseModel):
    """One alert-channel request of this tick; ``error`` is set when it could not be sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    condition: str
    outcome: EnumDeliveryCondition
    episode: str
    error: str = ""


class ModelTemporalHealthAlarmResult(BaseModel):
    """What the tick found and which row, if any, it wrote."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Literal["healthy", "unhealthy"]
    reasons: tuple[str, ...] = ()
    row_kind: Literal["none", "alarm", "recovery"] = "none"
    row: str = ""
    outcome: Literal["none", "appended", "unappended"] = "none"
    episode: str = ""
    error: str = ""
    schedule_rows: tuple[ModelScheduleAlarmRow, ...] = ()
    unread_schedules: tuple[str, ...] = ()
    notices: tuple[ModelAlarmNotice, ...] = ()
