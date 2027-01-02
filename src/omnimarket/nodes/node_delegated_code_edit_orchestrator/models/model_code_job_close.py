# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of closing one code job (OMN-28279)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_code_job_event import (
    EnumCodeJobFinalTests,
    ModelCodeJobEnded,
    ModelCodeJobPlanned,
    ModelCodeJobTraced,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    EnumCodeEditStatus,
    ModelCheckResult,
    ModelTurnReply,
)

__all__ = ["ChecksWithTurn", "ModelCodeJobClose", "ModelCodeJobClosed"]


#: A check and the number of the turn it ran after.
ChecksWithTurn = tuple[tuple[int, ModelCheckResult], ...]


class ModelCodeJobClose(BaseModel):
    """What closing one code job needs, and nothing else."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    planned: ModelCodeJobPlanned
    caller_lane: str | None = None
    ticket: str | None = None
    status: EnumCodeEditStatus
    replies: tuple[ModelTurnReply, ...] = ()
    checks: tuple[ModelCheckResult, ...] = ()
    final_tests: EnumCodeJobFinalTests | None = None
    segment: int = Field(default=1, ge=1)
    #: The turn of the first reply; a resumed job goes on counting.
    first_turn: int = Field(default=1, ge=1)
    #: What ran outside ``checks``, in order, each with the number of the turn it ran after.
    other_checks: ChecksWithTurn = ()


class ModelCodeJobClosed(BaseModel):
    """The two events closing one code job builds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ended: ModelCodeJobEnded
    traced: ModelCodeJobTraced
