# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's delegation check tenant failing condition (OMN-28022)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumDelegationCheckTenantOutcome(StrEnum):
    """OK: every watched tenant's newest judged run passed. ALARM: one failed in a row. INDETERMINATE: unread."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelDelegationCheckTenantCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelDelegationCheckTenantResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDelegationCheckTenantOutcome
    #: One entry per alarming tenant: its subject and detail.
    alarms: tuple[str, ...]
    #: Why a tenant could not be judged; an unreadable tenant never stops the others.
    reasons: tuple[str, ...]
    #: What the delivery did, one entry per subject.
    delivery: tuple[str, ...] = ()
    failure: str = ""


class ModelDelegationCheckTenantRules(BaseModel):
    """The contract's ``delegation_check_tenant_failing`` block; neither value has a default in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: How many of a tenant's newest judged runs must all have failed before it alarms.
    consecutive_failures: int = Field(ge=1)
    #: The bound on one exposure read.
    timeout_seconds: float = Field(gt=0)


__all__ = [
    "EnumDelegationCheckTenantOutcome",
    "ModelDelegationCheckTenantCommand",
    "ModelDelegationCheckTenantResult",
    "ModelDelegationCheckTenantRules",
]
