# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The destination a command would act on, read now."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPrLandingWindowTarget(BaseModel):
    """One pull request at one head on one base tip, for one ticket and dispatch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    pr_number: int
    pr_node_id: str
    head_sha: str
    base_ref: str
    base_sha: str
    ticket: str
    dispatch_id: str
    method: str
