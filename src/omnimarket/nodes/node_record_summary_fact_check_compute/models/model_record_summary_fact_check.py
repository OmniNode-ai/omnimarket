# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result for the record-summary fact check."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_extraction_rules import (
    ModelExtractionRules,
)

FailCode = Literal[
    "dropped_fact",
    "unsupported_fact",
    "invented_slot",
    "status_word_unsupported",
    "absence_claim_unsupported",
    "number_unsourced",
    "identifier_unsourced",
    "grounding_failed",
]


class ModelGroundingVerdict(BaseModel):
    """One mandatory grounding check's result, supplied by the caller."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    check: str
    evaluated: bool
    passed: bool
    applicable: bool = True
    reason: str = ""


class ModelFactTuple(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    field: str
    entity: str
    attribute: str
    value: str


class ModelFailedFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    code: FailCode
    field: str = ""
    entity: str = ""
    attribute: str = ""
    value: str = ""
    detail: str = ""


class ModelMetricRow(BaseModel):
    """Extractor recall and precision for one kind and field ('ALL' kind aggregates every kind)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: str
    field: str
    critical: bool
    instances: int
    recall: float
    precision: float
    # one-sided 95 percent upper bound on the miss rate
    upper_bound: float
    unvalidated: bool


class ModelRecordSummaryFactCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    record_text: str
    kind: str
    summary: str
    rules: ModelExtractionRules
    # the hash the caller says the rules have, and the hash its policy holds now
    rules_hash: str
    current_rules_hash: str
    grounding: tuple[ModelGroundingVerdict, ...]


class ModelRecordSummaryFactCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    verdict: Literal["pass", "refused", "unevaluated", "stale_rules"]
    failed_facts: tuple[ModelFailedFact, ...]
    rules_hash: str
    checks_unevaluated: tuple[str, ...]


__all__ = [
    "FailCode",
    "ModelFactTuple",
    "ModelFailedFact",
    "ModelGroundingVerdict",
    "ModelMetricRow",
    "ModelRecordSummaryFactCheckRequest",
    "ModelRecordSummaryFactCheckResult",
]
