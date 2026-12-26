# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work unit a planned lab-fill item declares, and what its start emits (OMN-27841).

node_lab_fill_plan_compute carries it from a candidate to the dispatch item,
node_lab_fill_orchestrator turns it into one planned-unit event carrying the lab work
unit command, or a refused event. node_lab_fill_unit_reducer stores one row per
unit, and the orchestrator sends the command when the row is new. None imports another's models.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitRequest


class ModelLabFillWorkUnit(BaseModel):
    """One command at one pushed commit that a planned item runs instead of a worker."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    commit_sha: str
    argv: tuple[str, ...] = Field(..., min_length=1)
    timeout_seconds: int = Field(..., ge=1)
    kind: Literal["test", "build", "lint", "other"] = "other"
    need_tools: tuple[str, ...] = ()


class ModelLabFillUnitDispatched(BaseModel):
    """One unit command was published for one planned lane."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    lane: str
    ticket: str
    dispatched_to: str


class ModelLabFillUnitPlanned(BaseModel):
    """One planned item that has a unit command, not yet sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    ticket: str
    command: ModelLabWorkUnitRequest


class ModelLabFillUnitState(BaseModel):
    """The state one event left a stored unit in; ``sent`` carries its command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    lane: str
    ticket: str
    host: str
    state: Literal[
        "sent",
        "taken",
        "outcome_unknown",
        "not_taken",
        "finished",
        "failed",
        "refused",
    ]
    exit_code: int | None = None
    detail: str = ""
    command: ModelLabWorkUnitRequest | None = None


class ModelLabFillUnitCheckDue(BaseModel):
    """One runtime tick asks whether one sent unit has waited past the stored limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    tick_now: int
    limit_seconds: int = Field(..., ge=1)


class ModelLabFillUnitRefused(BaseModel):
    """One planned item got no unit command, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    lane: str
    ticket: str
    host: str
    refused_reason: str = Field(..., min_length=1)


__all__: list[str] = [
    "ModelLabFillUnitCheckDue",
    "ModelLabFillUnitDispatched",
    "ModelLabFillUnitPlanned",
    "ModelLabFillUnitRefused",
    "ModelLabFillUnitState",
    "ModelLabFillWorkUnit",
]
