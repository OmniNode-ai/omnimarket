# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool


class ModelProofReason(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    code: str


class ModelProofObservation(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)
    answer: Literal["PROVEN", "DRAFT"]
    reasons: tuple[ModelProofReason, ...]
    ledger_checked: StrictBool
    proof: str
    exempt: str
