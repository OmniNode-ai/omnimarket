# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Delegation request wire DTO."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.models.delegation.wire.model_budget import ModelBudgetLimits
from omnimarket.models.delegation.wire.model_token_limits import (
    DELEGATION_DEFAULT_MAX_TOKENS,
)

EnumQualityContractMode = Literal["extend_task_class", "replace_task_class"]

SUPPORTED_ACCEPTANCE_CRITERIA = frozenset(
    {
        "compiles_without_errors",
        "concise",
        "covers_args_returns_raises",
        "covers_edge_cases",
        "covers_error_paths",
        "cites_specific_lines",
        "docstring_present",
        "exactly_two_sentences",
        "explains_tradeoffs",
        "final_artifact_only",
        "follows_codebase_conventions",
        "follows_google_style",
        "methodical_analysis",
        "no_obvious_regressions",
        "no_refusal",
        "output_parses",
        "passes_existing_tests",
        "plain_text_only",
        "response_non_empty",
        "signature_preserved",
        "step_by_step_explanation",
        # OMN-15196: "sub_tasks_verified" RETIRED -- its keyword-heuristic
        # implementation is deleted from handler_quality_gate.py, and it never
        # had a working deterministic-check dispatch entry anyway (acceptance_
        # criteria flows into dod_deterministic, not dod_heuristic, where this
        # name lived) -- naming it here would already MALFORMED-fail as an
        # unsupported deterministic check.
        "task_completed",
        "uses_pytest_mark_unit",
    }
)
MAX_WORDS_PER_SENTENCE_RE = re.compile(r"^max_words_per_sentence_([1-9]\d*)$")


def validate_acceptance_criteria(criteria: tuple[str, ...]) -> tuple[str, ...]:
    """Validate request-level quality criteria before they enter dispatch."""

    unsupported = [
        item
        for item in criteria
        if item not in SUPPORTED_ACCEPTANCE_CRITERIA
        and not MAX_WORDS_PER_SENTENCE_RE.match(item)
    ]
    if unsupported:
        joined = ", ".join(sorted(unsupported))
        raise ValueError(f"unsupported acceptance criteria: {joined}")
    return criteria


class ModelDelegationRequest(BaseModel):
    """Delegation command: prompt, task type, source context, and quality contract."""

    model_config = ConfigDict(frozen=True, extra="forbid", from_attributes=True)

    prompt: str = Field(
        ..., description="The user prompt to delegate to the local LLM."
    )
    task_type: Literal[
        "test",
        "document",
        "research",
        "code_generation",
        "code_review",
        "refactor",
        "reasoning",
        "complex_reasoning",
        "planning",
        "review",
        "summarization",
        "agent_delegation",
        "escalation",
        "evidence_comment",
        "documentation",
        "validator_generation",
        "brief_drafting",
        "extraction_proposer",
        "tail_summary",
        "context_selection",
        "context_compaction",
    ] = Field(
        ...,
        description="Classification of the delegation task.",
    )
    source_session_id: str | None = Field(
        default=None,
        description="Session that originated the delegation request.",
    )
    source_file_path: str | None = Field(
        default=None,
        description="File context for the delegation, if any.",
    )
    context_pack: str = Field(
        default="",
        description=(
            "Optional assembled context injected ahead of the prompt for context "
            "ON/OFF experiments. Empty string means no context pack."
        ),
    )
    context_pack_hash: str = Field(
        default="",
        description=(
            "Stable hash of context_pack for projection readback and ROI "
            "measurement. Empty string means no context pack was injected."
        ),
    )
    correlation_id: UUID = Field(
        ...,
        description="Unique identifier for tracking through the pipeline.",
    )
    max_tokens: int = Field(
        default=DELEGATION_DEFAULT_MAX_TOKENS,
        gt=0,
        description=(
            "Maximum tokens for the LLM response. No ceiling here: the selected "
            "model's own documented maximum output is applied at routing."
        ),
    )
    emitted_at: datetime = Field(
        ...,
        description="Timestamp when the request was created.",
    )
    output_schema_key: str | None = Field(
        default=None,
        description=(
            "When set, the orchestrator runs the schema-compliance loop: it validates each "
            "inference response against the registry-resolved schema and emits repair prompts "
            "on validation failure. None = legacy single-attempt path."
        ),
    )
    compliance_budget: ModelBudgetLimits | None = Field(
        default=None,
        description=(
            "Budget ceilings (tokens, cost, elapsed time) the compliance loop enforces between "
            "repair attempts. Required when ``output_schema_key`` is set."
        ),
    )
    quality_contract_mode: EnumQualityContractMode = Field(
        default="extend_task_class",
        description="How request-level acceptance criteria interact with task-class DoD.",
    )
    acceptance_criteria: tuple[str, ...] = Field(
        default=(),
        description="Request-level quality checks enforced by the quality gate.",
    )

    @field_validator("context_pack", "context_pack_hash")
    @classmethod
    def _strip_context_fields(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _validate_compliance_loop_config(self) -> Self:
        if self.output_schema_key is not None and self.compliance_budget is None:
            msg = (
                "compliance_budget is required when output_schema_key is set "
                "(the compliance loop has nothing to evaluate against without "
                "token / cost / time ceilings)"
            )
            raise ValueError(msg)
        validate_acceptance_criteria(self.acceptance_criteria)
        if not self.context_pack and self.context_pack_hash:
            return self.model_copy(update={"context_pack_hash": ""})
        return self


__all__: list[str] = [
    "DELEGATION_DEFAULT_MAX_TOKENS",
    "MAX_WORDS_PER_SENTENCE_RE",
    "SUPPORTED_ACCEPTANCE_CRITERIA",
    "EnumQualityContractMode",
    "ModelDelegationRequest",
    "validate_acceptance_criteria",
]
