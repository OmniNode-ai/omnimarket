# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelTestRunLimitsPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_seconds: int
    max_timeout_seconds: int
    mem_bytes: int
    max_mem_bytes: int
    headroom_percent: int
    records_min: int
    records_used: int
    records_folder: str
    test_path_root: str
    narrowing_options: list[str]
    guard_mem_flag: str
    log_tail_bytes: int


class ModelTestRunRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    duration_seconds: float = Field(ge=0)
    mem_peak_bytes: int | None = None


class ModelTestRunLimitsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: list[str]
    timeout_seconds: int
    records: list[ModelTestRunRecord] = Field(default_factory=list)
    policy: ModelTestRunLimitsPolicy


class ModelTestRunLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    whole_run: bool
    timeout_seconds: int
    mem_bytes: int
    argv: list[str]
    records_used: int


__all__ = [
    "ModelTestRunLimits",
    "ModelTestRunLimitsPolicy",
    "ModelTestRunLimitsRequest",
    "ModelTestRunRecord",
]
