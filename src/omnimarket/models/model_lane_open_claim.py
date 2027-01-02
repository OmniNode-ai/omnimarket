# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Records of the one-open-claim decisions (OMN-28694); written by node_node_frame_compute."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_lane_open_claim import (
    EnumLaneAction,
    EnumLaneAdmission,
    EnumLanePlanAction,
    EnumLanePrepared,
    EnumLanePrior,
    EnumLaneRead,
    EnumLaneReason,
    EnumLaneRowKind,
    EnumLaneSetting,
    EnumLaneStorage,
)


class ModelLaneRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    position: int
    kind: EnumLaneRowKind
    stamp: str
    run: str
    is_runner: bool
    is_child: bool
    closed_position: int | None


class ModelLaneAdmissionFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelLaneRow, ...]
    asked_run: str
    history_read: bool


class ModelLaneAdmissionResult(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumLaneAdmission
    outstanding_runs: tuple[str, ...]
    outstanding_positions: tuple[int, ...]


class ModelLaneOpenClaimComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: ModelLaneAdmissionFacts


class ModelLaneOpenClaimComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admit: ModelLaneAdmissionResult


class ModelLaneLedgerRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: int
    row_type: str
    lane: str
    stamp: str
    run: str
    actor: str
    host: str
    parent_ticket: str


class ModelLaneCheck(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: int
    lane: str
    asked_run: str
    earlier_row_ids: tuple[int, ...]


class ModelLanePlan(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: EnumLanePlanAction
    reason: EnumLaneReason
    checks: tuple[ModelLaneCheck, ...]
    stated_reason: EnumLaneReason | None


class ModelLaneOpenClaimPlanComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelLaneLedgerRow, ...]
    setting: EnumLaneSetting
    storage: EnumLaneStorage
    prior: EnumLanePrior


class ModelLaneOpenClaimPlanComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_lane_checks: ModelLanePlan


class ModelLaneHistoryFact(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    ledger_seq: int | None
    db_time: datetime


class ModelLaneStoredRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    fact: ModelLaneHistoryFact
    row: ModelLaneLedgerRow


class ModelLaneClose(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    closing_row_id: int
    claim_row_id: int | None


class ModelLaneResolution(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_ids: tuple[int, ...]
    closes: tuple[ModelLaneClose, ...]


class ModelLaneOrder(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_ids: tuple[int, ...]


class ModelLanePrepared(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumLanePrepared
    orders: tuple[ModelLaneOrder, ...]
    admissions: tuple[ModelLaneAdmissionFacts, ...]


class ModelLaneOpenClaimHistoryComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stored: tuple[ModelLaneStoredRow, ...]
    earlier: tuple[ModelLaneLedgerRow, ...]
    lane: str
    asked_run: str
    read: EnumLaneRead
    resolved: tuple[ModelLaneResolution, ...]


class ModelLaneOpenClaimHistoryComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prepare_lane_history: ModelLanePrepared


class ModelLaneCheckOutcome(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    asked_run: str
    state: EnumLanePrepared
    orders: tuple[ModelLaneOrder, ...]
    answers: tuple[ModelLaneAdmissionResult, ...]


class ModelLaneCompletion(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: EnumLaneAction
    reason: EnumLaneReason
    lane: str
    open_count: int
    claims: tuple[ModelLaneLedgerRow, ...]


class ModelLaneOpenClaimCompletionComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    planned: int
    outcomes: tuple[ModelLaneCheckOutcome, ...]
    rows: tuple[ModelLaneLedgerRow, ...]


class ModelLaneOpenClaimCompletionComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    complete_lane_admission: ModelLaneCompletion
