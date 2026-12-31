# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ModelVerifyResult — result from the verify effect node.

Related:
    - OMN-7581: migrate node_verify_effect to omnimarket
    - OMN-7575: Build loop migration epic
"""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

# The module, not the name: the handler imports these models, so it may still be
# loading when this package is imported.
from omnimarket.nodes.node_verify_effect.handlers import handler_verify
from omnimarket.nodes.node_verify_effect.models.model_verify_check import (
    ModelVerifyCheck,
)


class ModelVerifyResult(BaseModel):
    """Result from the verify effect node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(..., description="Build loop cycle correlation ID.")
    all_critical_passed: bool = Field(
        ..., description="Whether all critical checks passed."
    )
    checks: tuple[ModelVerifyCheck, ...] = Field(
        ..., description="Individual check results."
    )
    warnings: tuple[str, ...] = Field(
        default_factory=tuple, description="Non-critical warnings."
    )

    @model_validator(mode="before")
    @classmethod
    def _recompute_an_old_stored_verdict(cls, data: object) -> object:
        # A result stored before checks carried a state holds a verdict that
        # nothing looked at, so it is computed anew from the checks.
        if not isinstance(data, dict):
            return data
        raw = data.get("checks")
        if not isinstance(raw, list | tuple):
            return data
        if not any(isinstance(c, dict) and "state" not in c for c in raw):
            return data
        checks = tuple(ModelVerifyCheck.model_validate(c) for c in raw)
        return {
            **data,
            "all_critical_passed": handler_verify.all_critical_passed(checks),
        }

    @model_validator(mode="after")
    def _claim_is_carried(self) -> ModelVerifyResult:
        if self.all_critical_passed and not handler_verify.all_critical_passed(
            self.checks
        ):
            msg = "all_critical_passed=true is not carried by its checks"
            raise ValueError(msg)
        return self


__all__: list[str] = ["ModelVerifyResult"]
