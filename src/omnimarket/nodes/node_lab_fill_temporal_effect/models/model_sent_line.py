# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and answer of the reading of one sent line (OMN-28592)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, StrictBool

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "EnumSentLineVerdict",
    "ModelSentLine",
    "ModelSentLineAnswer",
    "ModelSentLineRequest",
    "ModelStartEvidence",
]


class EnumSentLineVerdict(StrEnum):
    STARTED = "started"
    FAILED = "failed"
    WAIT = "wait"
    HOLD = "hold"


class ModelSentLine(BaseModel):
    model_config = _FROZEN

    started_at: AwareDatetime
    clock_passed: StrictBool


class ModelStartEvidence(BaseModel):
    model_config = _FROZEN

    claim_at: AwareDatetime | None
    end_at: AwareDatetime | None
    failed_at: AwareDatetime | None


class ModelSentLineRequest(BaseModel):
    model_config = _FROZEN

    send: ModelSentLine
    evidence: ModelStartEvidence


class ModelSentLineAnswer(BaseModel):
    model_config = _FROZEN

    verdict: EnumSentLineVerdict
