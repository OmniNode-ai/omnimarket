# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Typed cause-grounding policy declared by the quality gate's contract.

OMN-26777. The parsed form of the ``cause_grounding`` block in the node's
``contract.yaml``: the patterns that capture a cause an answer states, the words
that disclose the cause is not known, and how much of a stated cause the input
must hold. They are contract facts, not handler constants.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_identifier_grounding import (
    ModelIdentifierGroundingFailurePolicy,
)


class ModelCauseGroundingPolicy(BaseModel):
    """The contract-declared cause-grounding policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_version: str = Field(..., min_length=1)
    check_name: str = Field(..., min_length=1)
    applies_when_source_matches: tuple[str, ...] = Field(
        ...,
        min_length=1,
        description=(
            "Python re patterns. The check runs only when the input matches one: "
            "a prompt that asks for a cause. A prompt that asks to explain or "
            "design something is answered with reasoning ('because ...') that "
            "the input cannot hold, and refusing it would refuse the class."
        ),
    )
    cause_patterns: tuple[str, ...] = Field(
        ...,
        min_length=1,
        description=(
            "Python re patterns, each with a named group ``cause``. The text the "
            "group captures is a cause the answer states."
        ),
    )
    statement_split: str = Field(
        ...,
        min_length=1,
        description="Python re pattern cutting an answer into statements.",
    )
    excluded_answer_spans: tuple[str, ...] = Field(default=())
    disclosure_markers: tuple[str, ...] = Field(
        default=(),
        description=(
            "Python re patterns. A statement that matches one discloses that the "
            "cause is not known or not given, so it states no cause."
        ),
    )
    stated_task_marker: str | None = Field(
        default=None,
        description=(
            "The line before the task in a prompt stated with computed facts. "
            "Only the text after it is read for material (OMN-19432)."
        ),
    )
    unanswered_markers: tuple[str, ...] = Field(
        default=(),
        description=(
            "Python re patterns. A statement that matches one only says the cause "
            "is not known or asks for more input (OMN-19432)."
        ),
    )
    unanswered_contrast_patterns: tuple[str, ...] = Field(
        default=(),
        description=(
            "Python re patterns. A statement that matches one goes on to say "
            "something, so it is not only a disclosure."
        ),
    )
    stop_words: tuple[str, ...] = Field(
        default=(),
        description="Lowercase words that carry no content and are not looked up.",
    )
    min_word_length: int = Field(default=4, ge=2)
    stem_length: int = Field(
        default=5,
        ge=3,
        description="A word grounds by its first N letters, so 'colour' meets 'colours'.",
    )
    min_grounded_fraction: float = Field(
        default=0.5,
        gt=0.0,
        le=1.0,
        description=(
            "The share of a cause's content words the input must hold for the "
            "cause to count as taken from it."
        ),
    )
    failure_policy: ModelIdentifierGroundingFailurePolicy = Field(
        default_factory=ModelIdentifierGroundingFailurePolicy
    )

    @field_validator(
        "excluded_answer_spans",
        "disclosure_markers",
        "unanswered_markers",
        "unanswered_contrast_patterns",
        "statement_split",
    )
    @classmethod
    def _patterns_compile(
        cls, patterns: tuple[str, ...] | str
    ) -> tuple[str, ...] | str:
        for pattern in (patterns,) if isinstance(patterns, str) else patterns:
            re.compile(pattern)
        return patterns

    @field_validator("cause_patterns")
    @classmethod
    def _cause_patterns_name_the_cause(
        cls, patterns: tuple[str, ...]
    ) -> tuple[str, ...]:
        for pattern in patterns:
            if "cause" not in re.compile(pattern).groupindex:
                raise ValueError(
                    f"cause pattern declares no (?P<cause>...) group: {pattern!r}"
                )
        return patterns

    @field_validator("stop_words")
    @classmethod
    def _stop_words_are_lowercase(cls, words: tuple[str, ...]) -> tuple[str, ...]:
        for word in words:
            if word != word.lower() or not word.strip():
                raise ValueError(f"stop word must be lowercase: {word!r}")
        return words


class ModelUngroundedCause(BaseModel):
    """One cause an answer states that the input does not hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cause: str = Field(
        ..., min_length=1, description="The cause as the answer wrote it."
    )
    grounded_words: int = Field(..., ge=0)
    content_words: int = Field(..., ge=1)
    statement: str = Field(..., min_length=1)

    def rendered(self) -> str:
        """``theme setting in your terminal (0 of 4 words in the input)``."""
        return (
            f"{self.cause[:60]} "
            f"({self.grounded_words} of {self.content_words} words in the input)"
        )


class ModelCauseGroundingVerdict(BaseModel):
    """Outcome of evaluating cause grounding for one response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    evaluated: Literal[True, False]
    checked_count: int = Field(default=0, ge=0)
    ungrounded: tuple[ModelUngroundedCause, ...] = Field(default=())
