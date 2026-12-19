# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The verdict, the day-over-day step diff and the ordered findings for one report."""

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_daily_report_check_compute.models.model_daily_report_finding import (
    ModelDailyReportFinding,
)
from omnimarket.nodes.node_daily_report_check_compute.models.model_daily_step_change import (
    ModelDailyStepChange,
)


class ModelDailyReportCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    ok: bool
    changes: tuple[ModelDailyStepChange, ...]
    findings: tuple[ModelDailyReportFinding, ...]
