# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the node."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelCommitRoundVerdictRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rounds: list[list[str]]
    ceiling: int = Field(ge=1)


class ModelCommitRoundVerdictResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Literal["passed", "go_on", "stop"]
    at: list[str]
    reason: Literal[
        "all_passed", "new_place", "same_place_twice", "ceiling", "no_round"
    ]


__all__ = ["ModelCommitRoundVerdictRequest", "ModelCommitRoundVerdictResult"]
