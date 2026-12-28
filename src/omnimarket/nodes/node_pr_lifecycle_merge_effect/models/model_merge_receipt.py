# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the GitHub adapter did with one change (OMN-28672)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_pr_sweep_conclusion import EnumPrMergeAction


class ModelPrMergeReceipt(BaseModel):
    """The adapter's typed answer to one merge request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str
    action: EnumPrMergeAction
    detail: str


__all__ = ["ModelPrMergeReceipt"]
