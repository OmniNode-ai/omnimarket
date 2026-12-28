# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two answer-limit facts a reader on the way back of a delegation accepts (OMN-28664).

Readers come first: no producer sets these yet. Both are present or both are absent, and an
absent fact is left out of the dump, so a message without them serialises as before.
"""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.enums.enum_answer_limit_source import EnumAnswerLimitSource

#: The wire keys of the two facts.
ANSWER_LIMIT_WIRE_KEYS: frozenset[str] = frozenset(
    {"answer_limit_tokens", "answer_limit_source"}
)


class ModelAnswerLimitFacts(BaseModel):
    """Which answer limit counted, and who set it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    answer_limit_tokens: int | None = Field(
        default=None,
        gt=0,
        strict=True,
        exclude_if=lambda value: value is None,
        description="The answer limit in tokens that counted; absent when not stated.",
    )
    answer_limit_source: EnumAnswerLimitSource | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Who set that limit; absent when not stated.",
    )

    @model_validator(mode="after")
    def refuse_half_an_answer_limit(self) -> Self:
        if (self.answer_limit_tokens is None) != (self.answer_limit_source is None):
            raise ValueError(
                "answer_limit_tokens and answer_limit_source must be provided together"
            )
        return self


__all__ = ["ANSWER_LIMIT_WIRE_KEYS", "ModelAnswerLimitFacts"]
