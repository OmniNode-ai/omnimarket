# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The records of the one final-tests decision, as the node frame wrote them (OMN-28279).

Frame request: tests/nodes/node_delegated_code_edit_orchestrator/examples/final_tests_frame_request.json
"""

from __future__ import annotations

from enum import StrEnum, auto

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_code_job_event import (
    EnumCodeJobFinalTests as FinalTests,
)


class CheckStatus(StrEnum):
    """One closed set of the protocol."""

    PASSED = auto()
    FAILED = auto()
    TIMEOUT = auto()
    INFRA_ERROR = auto()


class CheckFact(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: CheckStatus
    exit_code: int | None


class SuiteFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    checks: tuple[CheckFact, ...] | None


class FinalTestsAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    final_tests: FinalTests


__all__ = [
    "CheckFact",
    "CheckStatus",
    "FinalTests",
    "FinalTestsAnswer",
    "SuiteFacts",
]
