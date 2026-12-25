# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_plan_audit_compute.models.model_plan_code_facts import (
    ModelPlanCodeFacts,
)


class ModelPlanAuditComputeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    plan_path: str = Field(
        description=(
            "Absolute path to the plan file (YAML or Markdown) to audit, or to a "
            "directory of plan files (each *.md/*.yaml/*.yml audited; other files "
            "reported as SKIPPED)"
        )
    )
    code_facts: ModelPlanCodeFacts | None = Field(
        default=None,
        description=(
            "Graph facts at the plan's read commit and at the tip; when given, "
            "cited symbols that changed or are gone are flagged"
        ),
    )
