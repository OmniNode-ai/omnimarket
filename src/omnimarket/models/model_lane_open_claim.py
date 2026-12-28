# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Records of the one-open-claim decision (OMN-28694); written by node_node_frame_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_lane_open_claim import (
    EnumLaneAdmission,
    EnumLaneRowKind,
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


class ModelLaneOpenClaimComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: ModelLaneAdmissionFacts


class ModelLaneOpenClaimComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admit: ModelLaneAdmissionResult
