# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the workflow-lane orphan-CLAIM judge (OMN-19998).

The caller has already read the harness run record of a finished workflow and the ledger rows;
it hands them over as facts. The judge reads no file, no clock and no bus.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

__all__: list[str] = [
    "ModelLaneRequeue",
    "ModelWorkflowAgentRecord",
    "ModelWorkflowLaneOrphanClaimRequest",
    "ModelWorkflowLaneOrphanClaimResult",
]


class ModelWorkflowAgentRecord(BaseModel):
    """One agent of a finished workflow, as the harness run record names it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    state: str
    error: str = ""
    error_text: str = ""
    lane: str
    claim_time: str


class ModelLaneRequeue(BaseModel):
    """A request to run a lane again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    claim_time: str


class ModelWorkflowLaneOrphanClaimRequest(BaseModel):
    """The agents of one finished workflow, the ledger rows to read and the row stamp."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agents: tuple[ModelWorkflowAgentRecord, ...] = ()
    ledger_lines: tuple[str, ...] = ()
    stamp: str


class ModelWorkflowLaneOrphanClaimResult(BaseModel):
    """The TERMINAL rows to append and the lanes to requeue."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    terminal_rows: tuple[str, ...] = ()
    requeues: tuple[ModelLaneRequeue, ...] = ()
