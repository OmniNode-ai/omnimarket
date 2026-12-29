# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one scheduled pass read and got back about its versions row, and the record it keeps (OMN-28582)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_versions_row_delivery import Delivery
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome


class ModelVersionsRowPlanRequest(BaseModel):
    """The printed report and the run's environment, with the names the contract gives."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    printed: str
    environ: Mapping[str, str]
    lane: str
    command_env: str
    host_env: str
    at: datetime


class ModelVersionsRowPlan(BaseModel):
    """What there is to send; ``asked_id`` is set only when the row, the command and the host are all there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: str = ""
    command: str = ""
    host: str = ""
    asked_id: str | None = None


class ModelVersionsRowRun(BaseModel):
    """One pass as it ended: the report's code, the plan and what the send answered or raised."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ran_at: str
    report_code: int
    report: Path | None
    plan: ModelVersionsRowPlan
    outcome: ModelAppendOutcome | None
    error: str | None
    undelivered_exit_code: int


class ModelVersionsRowDecided(BaseModel):
    """One pass and what the delivery decision said about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run: ModelVersionsRowRun
    delivery: Delivery


class ModelVersionsRowRunRecord(BaseModel):
    """The pass's exit code, the text of its evidence file and its one line on stderr."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    evidence: str
    line: str
