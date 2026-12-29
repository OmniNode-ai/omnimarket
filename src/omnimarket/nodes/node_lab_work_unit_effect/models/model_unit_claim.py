# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a pool host keeps about one unit id, and the answer to a claim (OMN-28560).

The record holds ids, the request digest, the state and the result. It holds no
request and no environment value.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

UnitClaimState = Literal["claimed", "outcome_unknown", "done"]
UnitOutcome = Literal["", "success", "failure"]


class ModelUnitClaim(BaseModel):
    """One stored claim. ``command_id`` is the envelope id of the command that claimed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    digest: str
    command_id: str
    state: UnitClaimState
    outcome: UnitOutcome = ""
    result: dict[str, object] | None = None


class ModelUnitClaimRequest(BaseModel):
    """One claim of one unit id in one claim folder."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claim_root: str
    work_unit_id: str
    digest: str
    command_id: str


class ModelUnitClaimVerdict(BaseModel):
    """``new`` runs; ``same`` and ``different`` never run; ``unknown`` runs nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: Literal["new", "same", "different", "unknown"]
    record: ModelUnitClaim | None = None


class ModelLabWorkClaimRetention(BaseModel):
    """Settings record ``lab_work_claim_retention``: how long a finished claim is kept,
    and how long the command topic keeps a command.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    retention_seconds: int = Field(..., ge=1)
    command_topic_retention_seconds: int = Field(..., ge=1)


class ModelLabWorkResultIdentity(BaseModel):
    """Settings record ``lab_work_result_identity``: whether a serving host writes the
    request's identity on the receipts and failures it publishes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    write_request_digest: StrictBool


__all__: list[str] = [
    "ModelLabWorkClaimRetention",
    "ModelLabWorkResultIdentity",
    "ModelUnitClaim",
    "ModelUnitClaimRequest",
    "ModelUnitClaimVerdict",
    "UnitClaimState",
    "UnitOutcome",
]
