# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's node-unreachable condition (OMN-27589)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumNodeUnreachableOutcome(StrEnum):
    """OK: every Ready node's kubelet answered. ALARM: one did not. INDETERMINATE: none failed and a read was not made."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelKubeletRead(BaseModel):
    """What one kubectl read of one node's kubelet gave back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    returncode: int
    stdout: str
    stderr: str


class ModelNodeUnreachableCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelNodeUnreachableResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumNodeUnreachableOutcome
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which nodes are unreachable on an ALARM.
    reasons: tuple[str, ...]
    evidence: str
    #: The Ready nodes whose kubelet answered; their open episodes end.
    reachable: tuple[str, ...] = ()
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumNodeUnreachableOutcome",
    "ModelKubeletRead",
    "ModelNodeUnreachableCommand",
    "ModelNodeUnreachableResult",
]
