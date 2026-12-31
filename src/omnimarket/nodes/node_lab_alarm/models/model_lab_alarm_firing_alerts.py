# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's firing-alerts condition (OMN-23934)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumFiringAlertsOutcome(StrEnum):
    """OK: no named rule fires. ALARM: one does. INDETERMINATE: a named rule could not be read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelFiringAlertInstance(BaseModel):
    """One firing series of an alert rule."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The series labels without ``alertname``.
    labels: dict[str, str] = Field(default_factory=dict)
    summary: str = ""
    active_since: str = ""


class ModelAlertRuleRead(BaseModel):
    """One alerting rule as Prometheus reports it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    #: ``ok`` once the rule has been evaluated without error.
    health: str = Field(min_length=1)
    firing: tuple[ModelFiringAlertInstance, ...] = ()


class ModelAlertRulesRequest(BaseModel):
    """One read of a Prometheus's alerting rules."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)


class ModelAlertRulesReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rules: tuple[ModelAlertRuleRead, ...]


class ModelFiringAlertsCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelFiringAlertsResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumFiringAlertsOutcome
    #: One ``rule/label=value: detail`` line per firing series of a named rule.
    alarms: tuple[str, ...]
    #: Why a named rule could not be judged.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumFiringAlertsOutcome",
    "ModelAlertRuleRead",
    "ModelAlertRulesReading",
    "ModelAlertRulesRequest",
    "ModelFiringAlertInstance",
    "ModelFiringAlertsCommand",
    "ModelFiringAlertsResult",
]
