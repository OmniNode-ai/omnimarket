# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the landing ledger relay node (OMN-27687)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EnumRelayMode(StrEnum):
    OBSERVE = "observe"  # build the rows, write nothing (beside the controller)
    ACT = "act"


class ModelRelayEscalation(BaseModel):
    """One ``report`` or ``request`` item of the escalation plan."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: Literal["report", "request"]
    short: str
    pr: str
    head: str
    reason: str


class ModelRelayPark(BaseModel):
    """The decision's ``escalate_operator`` action and the cause's record in its next state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: dict[str, Any]
    record: dict[str, Any] = Field(default_factory=dict)


class ModelRelayText(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cell_kind: str
    decision_kind: str
    template: str


class ModelRelaySettings(BaseModel):
    """The contract's ``relay`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sender_lane: str
    ticket: str
    requesting_host: str
    append_timeout_seconds: float
    tail_records: int
    detail_chars: int
    retell_seconds: int
    evidence_topic: str
    told_topic: str
    texts: dict[Literal["report", "request"], ModelRelayText]


class ModelRelayRequest(BaseModel):
    """One landing pass's ledger writes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    now: str = Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    mode: EnumRelayMode = EnumRelayMode.OBSERVE
    scope: str = "landing"
    orchestrator_lane: str = ""
    escalations: tuple[ModelRelayEscalation, ...] = ()
    parks: tuple[ModelRelayPark, ...] = ()
    parked_causes: tuple[dict[str, Any], ...] | None = Field(
        default=None,
        description="The causes the next state holds; set, the evidence snapshot is rebuilt from them.",
    )
    stalls: tuple[dict[str, Any], ...] = ()
    defects: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description="cause key -> {results, why} of failed cause runs.",
    )
    merge_outcomes: tuple[dict[str, Any], ...] = ()
    kept_out: tuple[dict[str, Any], ...] = ()
    ledger_rows: tuple[str, ...] = Field(
        default=(),
        description="CLAIM and MSG rows that name each hand-off and its parent lane.",
    )


class ModelRelayOutcome(BaseModel):
    """One decision-log row in the controller's kinds and outcomes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    subject: str
    outcome: str
    head_sha: str = ""
    gate: str = ""
    to: str = ""
    row: str = ""
    detail: str = ""


class ModelRelayResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    mode: EnumRelayMode
    outcomes: tuple[ModelRelayOutcome, ...] = ()


__all__ = [
    "EnumRelayMode",
    "ModelRelayEscalation",
    "ModelRelayOutcome",
    "ModelRelayPark",
    "ModelRelayRequest",
    "ModelRelayResult",
    "ModelRelaySettings",
    "ModelRelayText",
]
