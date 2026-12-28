# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings record, input and output of the lab alarm's deployment-not-ready condition (OMN-28596)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ModelDeploymentNotReadyBound(BaseModel):
    """The settings store's record ``node_lab_alarm_deployment_not_ready``. No default: the store holds the bound."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: How long a Deployment may have fewer ready copies than it wants before it alarms.
    max_not_ready_seconds: int = Field(ge=1)


class EnumDeploymentNotReadyOutcome(StrEnum):
    """OK: no Deployment is short past the bound. ALARM: one is. INDETERMINATE: none found and something was not measured."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelDeploymentNotReadyCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without keeping a first-seen time or delivering, so a probe changes nothing.
    write: bool = True


class ModelDeploymentNotReadyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDeploymentNotReadyOutcome
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which subjects alarm.
    reasons: tuple[str, ...]
    evidence: str
    #: ``<namespace>/<deployment>`` with what it wants, or gone from a namespace that was read; their episodes end.
    cleared: tuple[str, ...] = ()
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumDeploymentNotReadyOutcome",
    "ModelDeploymentNotReadyBound",
    "ModelDeploymentNotReadyCommand",
    "ModelDeploymentNotReadyResult",
]
