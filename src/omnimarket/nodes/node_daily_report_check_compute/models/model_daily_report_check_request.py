# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A daily report with the step scores of the two days it compares."""

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_daily_report_check_compute.models.model_daily_path_step import (
    ModelDailyPathStep,
)


class ModelDailyReportCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    text: str
    today_steps: tuple[ModelDailyPathStep, ...]
    yesterday_steps: tuple[ModelDailyPathStep, ...] = ()
