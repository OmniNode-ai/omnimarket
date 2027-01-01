# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of closing one code job (OMN-28279)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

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

__all__ = ["ModelCodeJobClose", "ModelCodeJobClosed"]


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


class ModelCodeJobClosed(BaseModel):
    """The two events closing one code job builds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ended: ModelCodeJobEnded
    traced: ModelCodeJobTraced
