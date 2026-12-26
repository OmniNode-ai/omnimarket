# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the record-summary fact check (a pure compute node)."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumRecordKind(StrEnum):
    """A record's kind is its source population."""

    INTEGRATION_BATCH = "integration_batch"
    INTEGRATION_PASS_TERMINAL = "integration_pass_terminal"
    LANE_TERMINAL = "lane_terminal"
    WORKFLOW_RESULT = "workflow_result"
    FIVE_WHYS = "five_whys"


class EnumFactCheckVerdict(StrEnum):
    PASS = "pass"
    REFUSE = "refuse"
    UNEVALUATED = "unevaluated"
    STALE_RULES = "stale_rules"


class ModelZeroPhrase(BaseModel):
    """A phrase that states a zero count, such as "no blockers" for blocked 0."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phrase: str
    label: str


class ModelExtractionRules(BaseModel):
    """The extraction rules of one kind-independent rule set; their hash rides on every verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    author_id: str
    author_model_family: str
    max_cue_tokens: int
    pr_states: tuple[str, ...]
    count_labels: tuple[str, ...]
    time_cues: tuple[str, ...]
    blocker_cues: tuple[str, ...]
    status_words: tuple[str, ...]
    zero_phrases: tuple[ModelZeroPhrase, ...]
    slot_labels: tuple[str, ...]
    slot_nouns: tuple[str, ...]
    mandatory_checks: tuple[str, ...]
    critical_fields: tuple[str, ...]
    allow_derived_sums: bool
    known_blind_spots: tuple[str, ...]


def rules_hash(rules: ModelExtractionRules) -> str:
    """Canonical sha256 of the rules: sorted keys, no whitespace."""
    canonical = json.dumps(
        rules.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ModelGroundingVerdict(BaseModel):
    """One grounding check's outcome, supplied by the caller."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_name: str
    evaluated: bool
    passed: bool | None = None
    applicable: bool = True
    reason: str = ""


class ModelFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str
    entity: str
    attribute: str
    value: str
    polarity: bool = True


class ModelFailedFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str
    fact: ModelFact | None = None
    detail: str = ""


class ModelRecordSummaryFactCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record_text: str
    kind: EnumRecordKind
    summary: str
    rules: ModelExtractionRules
    rules_hash: str
    grounding: tuple[ModelGroundingVerdict, ...] = ()


class ModelRecordSummaryFactCheckResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumFactCheckVerdict
    failed_facts: tuple[ModelFailedFact, ...]
    checks_unevaluated: tuple[str, ...]
    rules_hash: str
    blind_spots: tuple[str, ...] = ()


def verdict_is_current(
    result: ModelRecordSummaryFactCheckResult, current_rules: ModelExtractionRules
) -> bool:
    """A verdict whose rules hash differs from the current rules is not accepted."""
    return result.rules_hash == rules_hash(current_rules)
