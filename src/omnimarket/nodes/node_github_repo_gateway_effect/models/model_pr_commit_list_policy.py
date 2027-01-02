# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounds of the merged PR commit list, declared in contract.yaml."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPrCommitListPolicy(BaseModel):
    """``pr_commit_list`` of the gateway's contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    list_cap: int = Field(ge=1, description="A list this long cannot be proven whole.")
    max_message_bytes: int = Field(
        ge=1, description="All messages of one list, which one bus event must hold."
    )
