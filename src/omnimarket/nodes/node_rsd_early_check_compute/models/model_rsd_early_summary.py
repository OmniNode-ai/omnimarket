# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rows of many jobs and what they sum to (OMN-28584). A row's class is never read by a verdict."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    ModelEarlyCheckResult,
    ModelStartPapers,
)

UNCLASSED = "unclassed"


class ModelEarlyRow(BaseModel):
    """One input row: the job's class beside its start papers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_class: str = Field(default=UNCLASSED, alias="class", min_length=1)
    papers: ModelStartPapers


class ModelEarlySummaryRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelEarlyRow, ...]


class ModelEarlyCount(BaseModel):
    """Jobs of one class with one verdict on one question, over all jobs of that class."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_class: str
    question: str
    verdict: str
    jobs: int
    of: int


class ModelEarlySummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    results: tuple[tuple[str, ModelEarlyCheckResult], ...]
    counts: tuple[ModelEarlyCount, ...]
