# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model of the ``node_pr_landing_lab_prover_effect`` record of the settings store (OMN-27211).

The landing controller's lab step reads it when a second prover of a repository could start. With no record it runs one
prover per repository.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingLabProverOverlay(BaseModel):
    """How many lab provers may run side by side for one repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provers_per_repo: int = Field(..., ge=1, strict=True)
