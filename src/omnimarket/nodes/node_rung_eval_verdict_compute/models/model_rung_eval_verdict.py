# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the nightly rung eval verdict."""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.delegation.rung_eval.models import (
    ModelRungEvalCase,
    ModelRungEvalRow,
    ModelRungSpec,
)


class ModelRungEvalVerdictRequest(BaseModel):
    """Rows to judge.

    With no ``window_days`` no cell is expected, and with no ``fail_window_days``
    only the night ``through`` decides the status.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: list[ModelRungEvalRow]
    through: date
    rungs: list[ModelRungSpec] = Field(default_factory=list)
    cases: list[ModelRungEvalCase] = Field(default_factory=list)
    window_days: int | None = Field(default=None, ge=1)
    fail_window_days: int | None = Field(default=None, ge=1)


class ModelRungEvalVerdictResult(BaseModel):
    """The missing-cell report, the unanswered notice and the exit status."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    report: str
    notice: str
    exit_code: int
