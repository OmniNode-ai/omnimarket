# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The JSON report (the Markdown report is rendered from it) and the node result."""

from __future__ import annotations

from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

NOT_MEASURED: Final = "not measured"
RANKING_NOT_RUN: Final = "model ranking not run: one routable model"

Measured = int | Literal["not measured"]
MeasuredUsd = float | Literal["not measured"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelRateColumn(_Frozen):
    count: int
    n: int
    wilson_low: float
    wilson_high: float


class ModelFalseAccept(_Frozen):
    """False accepts among shipped hand-labelled records; never from the extractor."""

    source: Literal["hand_labels"]
    label_file_id: str | None
    numerator: int
    denominator: int


class ModelArmReport(_Frozen):
    arm_id: str
    stratum: Literal["primary", "reference"]
    raw_strict_pass: ModelRateColumn
    accept_rate: ModelRateColumn
    shipped: ModelRateColumn
    false_accept: ModelFalseAccept
    input_tokens: Measured
    output_tokens: Measured
    reasoning_tokens: Measured
    cache_read_tokens: Measured
    cache_write_tokens: Measured
    cost_usd: MeasuredUsd
    cells: int
    attempts: int
    replicate_cells: int


class ModelPairedDifference(_Frozen):
    """Arm minus incumbent on shipped-and-passing, in proportion points (0 to 1)."""

    arm_id: str
    incumbent_arm_id: str
    pairs: int
    clusters: int
    wins: int
    losses: int
    estimate: float
    two_sided_low: float
    two_sided_high: float
    adjusted_alpha: float
    adjusted_one_sided_low: float
    non_inferior: bool


class ModelSampleSize(_Frozen):
    verdict: Literal["sufficient", "inconclusive"]
    required: int
    cap: int
    available: int


class ModelRanking(_Frozen):
    status: Literal["ranked", "model ranking not run: one routable model"]
    arm_ids: tuple[str, ...]


class ModelKindReport(_Frozen):
    kind: str
    routable_backend_ids: tuple[str, ...]
    records: int
    arms: tuple[ModelArmReport, ...]
    differences: tuple[ModelPairedDifference, ...]
    sample_size: ModelSampleSize
    ranking: ModelRanking
    verdict: Literal["non_inferior", "not_non_inferior", "inconclusive", "no_candidate"]


class ModelExcludedCell(_Frozen):
    arm_id: str
    kind: str
    reason: str


class ModelEvalReport(_Frozen):
    mode: Literal["confirmatory", "dry_run"]
    d3_answered: bool
    d4_answered: bool
    exclusions: tuple[ModelExcludedCell, ...]
    kinds: tuple[ModelKindReport, ...]
    drift_line: str
    noise_line: str
    savings_sentence: str | None


class ModelRecordSummaryEvalResult(_Frozen):
    correlation_id: UUID
    status: Literal["completed", "refused"]
    refusals: tuple[str, ...]
    report: ModelEvalReport | None
    markdown: str | None
