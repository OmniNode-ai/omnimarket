# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the advisory red alarm (OMN-28193)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_advisory_red_alarm_compute.models.contract_config import (
    declared_config,
)


class ModelAdvisoryCauseRule(BaseModel):
    """A declared cause and the strings that put a refusal text in it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cause: str = Field(..., min_length=1)
    any_of: tuple[str, ...] = Field(..., min_length=1)


class ModelAdvisoryRedRow(BaseModel):
    """One red check on one pull request, with the text it refused with."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., min_length=1)
    pr: int = Field(..., ge=1)
    check: str = Field(..., min_length=1)
    required: bool
    refusal_text: str = ""


def _declared_causes() -> tuple[ModelAdvisoryCauseRule, ...]:
    return tuple(
        ModelAdvisoryCauseRule.model_validate(rule)
        for rule in declared_config()["causes"]
    )


def _declared_threshold() -> int:
    return int(declared_config()["default_threshold"])


class ModelAdvisoryRedAlarmRequest(BaseModel):
    """The red rows of one reading and the count that makes a group a finding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelAdvisoryRedRow, ...] = ()
    threshold: int = Field(default_factory=_declared_threshold, ge=1)
    causes: tuple[ModelAdvisoryCauseRule, ...] = Field(
        default_factory=_declared_causes,
        description="First match wins. Defaults to the node contract's rules.",
    )


class ModelAdvisoryRedGroup(BaseModel):
    """One (check, cause) group over the pull requests that share it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check: str
    cause: str
    count: int = Field(..., ge=1, description="Distinct pull requests.")
    pull_requests: tuple[str, ...]


class ModelAdvisoryRedAlarmResult(BaseModel):
    """Every group, and the groups at or over the threshold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    groups: tuple[ModelAdvisoryRedGroup, ...] = ()
    findings: tuple[ModelAdvisoryRedGroup, ...] = ()
    rows_read: int = 0
    required_rows: int = Field(
        default=0, description="Rows on required checks, which this alarm leaves alone."
    )
