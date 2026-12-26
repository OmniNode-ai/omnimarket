# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work unit a planned lab-fill item declares, and what its start emits (OMN-27841).

node_lab_fill_plan_compute carries it from a candidate to the dispatch item,
node_lab_fill_orchestrator turns it into one lab work unit command and a dispatched
event, An item it cannot start gets a refused event instead. node_lab_fill_unit_reducer folds
both. None imports another's models.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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


class ModelLabFillUnitRefused(BaseModel):
    """One planned item got no unit command, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str
    lane: str
    ticket: str
    host: str
    refused_reason: str = Field(..., min_length=1)


__all__: list[str] = [
    "ModelLabFillUnitDispatched",
    "ModelLabFillUnitRefused",
    "ModelLabFillWorkUnit",
]
