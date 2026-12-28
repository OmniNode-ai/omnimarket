# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the evidence-binds rule says about one entry it judged (OMN-28620)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class EnumBindsAnswer(StrEnum):
    GOOD = "good"
    MISSING_ENTRY = "missing_entry"
    INVALID_ENTRY = "invalid_entry"
    NO_HOSTED_PROOF = "no_hosted_proof"
    NOT_COVERED = "not_covered"


class ModelBindsEntryAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    item_id: str
    answer: EnumBindsAnswer
