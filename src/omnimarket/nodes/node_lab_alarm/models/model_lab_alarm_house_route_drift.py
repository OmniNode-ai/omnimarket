# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's house-route-drift condition (OMN-23906)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumHouseRouteDriftOutcome(StrEnum):
    """OK: every house row agrees. ALARM: one does not. INDETERMINATE: a source could not be read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelHouseRoute(BaseModel):
    """One house row of the routing overlay table: the route it forces for one task type."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_type: str = Field(min_length=1)
    backend_id: str = Field(min_length=1)
    endpoint_url: str = Field(min_length=1)
    model_name: str = Field(min_length=1)


class ModelLadderRung(BaseModel):
    """One rung of the delegation ladder: an address and the model declared there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str = Field(min_length=1)
    endpoint_url: str = Field(min_length=1)
    model_name: str = Field(min_length=1)
    #: A local server with no key of its own: its served model list can be read.
    probe: bool


class ModelHouseRouteDriftCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelHouseRouteDriftResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumHouseRouteDriftOutcome
    alarms: tuple[str, ...]
    #: One line per distinct route read: its address, model, task types and what was found.
    readings: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which routes drifted on an ALARM.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumHouseRouteDriftOutcome",
    "ModelHouseRoute",
    "ModelHouseRouteDriftCommand",
    "ModelHouseRouteDriftResult",
    "ModelLadderRung",
]
