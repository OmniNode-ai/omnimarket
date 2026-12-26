# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run manifest and the observed inputs of one record-summary evaluation."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelEvalRecord(_Frozen):
    record_sha256: str
    kind: str
    cluster_id: str
    weight: int = Field(default=1, ge=1)


class ModelFakeArmScript(_Frozen):
    """A fake-priced arm: outcomes are a fixed function of the record position."""

    fail_every: int = Field(default=0, ge=0)
    reject_every: int = Field(default=0, ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    reasoning_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    seconds: float = Field(default=1.0, ge=0)


class ModelEvalArm(_Frozen):
    arm_id: str
    stratum: Literal["primary", "reference"] = "primary"
    is_incumbent: bool = False
    is_candidate: bool = False
    backend_id: str | None = None
    max_attempts: int = Field(default=1, ge=0)
    usd_per_1k_input: float | None = None
    usd_per_1k_output: float | None = None
    fake: ModelFakeArmScript | None = None


class ModelArmExclusion(_Frozen):
    arm_id: str
    kind: str
    reason: str = Field(min_length=1)


class ModelRoutableBackend(_Frozen):
    backend_id: str
    destination_class: Literal["lab", "plan", "free"]
    healthy: bool


class ModelKindPlan(_Frozen):
    kind: str
    required_size: int = Field(ge=1)
    execution_cap: int = Field(default=400, ge=1)
    available_count: int = Field(ge=0)
    routable_backends: tuple[ModelRoutableBackend, ...] = ()


class ModelEvalManifest(_Frozen):
    """Everything that is fixed before the first call."""

    frozen_at: datetime
    development_records: tuple[ModelEvalRecord, ...]
    test_records: tuple[ModelEvalRecord, ...] = ()
    arms: tuple[ModelEvalArm, ...]
    exclusions: tuple[ModelArmExclusion, ...] = ()
    kind_plans: tuple[ModelKindPlan, ...]
    reference_record_sha256s: tuple[str, ...] = ()
    repeat_record_sha256s: tuple[str, ...] = ()
    d3_answered: bool = False
    d4_answered: bool = False
    margin: float = Field(default=0.10, gt=0, lt=1)
    familywise_alpha: float = Field(default=0.05, gt=0, lt=0.5)
    seed: int = 27667
    resamples: int = Field(default=2000, ge=100)


class ModelEvalCell(_Frozen):
    """One executed (record, arm, replicate) with what its receipt reported."""

    record_sha256: str
    arm_id: str
    replicate: int = Field(default=1, ge=1)
    source_sha256: str
    position: int = Field(ge=0)
    attempts: int = Field(default=1, ge=0)
    raw_strict_pass: bool
    accepted: bool
    shipped: bool
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    seconds: float | None = None


class ModelHandLabel(_Frozen):
    record_sha256: str
    arm_id: str
    critical_error: bool


class ModelHandLabelFile(_Frozen):
    label_file_id: str = Field(min_length=1)
    labels: tuple[ModelHandLabel, ...]


class ModelSavingsCounts(_Frozen):
    summarized_records: int = Field(ge=1)
    source_tokens: int = Field(ge=0)
    summary_tokens: int = Field(ge=0)


class ModelRecordSummaryEvalRequest(_Frozen):
    correlation_id: UUID
    mode: Literal["confirmatory", "dry_run"]
    manifest: ModelEvalManifest
    first_test_call_at: datetime | None = None
    cells: tuple[ModelEvalCell, ...] = ()
    hand_labels: ModelHandLabelFile | None = None
    savings_counts: ModelSavingsCounts | None = None
