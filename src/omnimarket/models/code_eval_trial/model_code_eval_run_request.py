# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run command of the code eval trial (OMN-23627, plan revision 44, task E1).

Exemplar: ``nodes/node_pr_landing_orchestrator/models/``. Field names say what
is measured: model arms and candidates. The run freezes one context and replicate
from the experimental design. Attempt budgets still come from the overlay.
"""

from __future__ import annotations

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.enums.enum_eval_engine import EnumEvalEngine
from omnimarket.models.model_factor_arm import EnumArmLabel


class ModelCodeEvalCandidate(BaseModel):
    """One merged change whose ticket contract binds the check (rule 3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(min_length=1)
    merge_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    contract_id: str = Field(pattern=r"^OMN-[0-9]+$")


class ModelCodeEvalArm(BaseModel):
    """One model backend, pinned for a whole sequence (rule 11)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1)
    backend_id: str = Field(min_length=1)
    engine: EnumEvalEngine | None = None

    @field_validator("engine")
    @classmethod
    def _an_arm_runs_a_model(
        cls, value: EnumEvalEngine | None
    ) -> EnumEvalEngine | None:
        if value in (EnumEvalEngine.NO_MODEL, EnumEvalEngine.UNKNOWN):
            raise ValueError(f"engine {value} names no model an arm can run")
        return value


class ModelCodeEvalRunRequest(BaseModel):
    """``onex.cmd.omnimarket.code-eval-run-requested.v1``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    tenant_id: str = Field(min_length=1)
    harness_revision: str = Field(min_length=1)
    publish_cells: bool
    candidates: tuple[ModelCodeEvalCandidate, ...] = Field(min_length=1)
    arms: tuple[ModelCodeEvalArm, ...] = Field(min_length=1)
    context_arm: EnumArmLabel = EnumArmLabel.OFF
    context_pack_hash: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")
    replicate: int = Field(default=0, ge=0, strict=True)
    replicate_count: int = Field(default=1, ge=1, strict=True)

    @model_validator(mode="after")
    def check_assignment(self) -> Self:
        if self.replicate >= self.replicate_count:
            raise ValueError("replicate must be smaller than replicate_count")
        if (self.context_arm != EnumArmLabel.OFF) != bool(self.context_pack_hash):
            raise ValueError(
                "context_pack_hash is required exactly for non-off contexts"
            )
        if len({arm.model for arm in self.arms}) != len(self.arms):
            raise ValueError("model arms must be unique within a run")
        return self


__all__ = ["ModelCodeEvalArm", "ModelCodeEvalCandidate", "ModelCodeEvalRunRequest"]
