# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one drain cycle did, by class, and the attempt state to feed the next one."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_hook_emit_drain_effect.models.model_hook_drain_attempt_state import (
    ModelHookDrainAttemptState,
)


class ModelHookDrainResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    published: dict[str, int] = Field(default_factory=dict)
    queued: dict[str, int] = Field(default_factory=dict)
    failed: dict[str, int] = Field(default_factory=dict)
    quarantined: dict[str, int] = Field(default_factory=dict)
    pending: dict[str, int] = Field(default_factory=dict)
    ledger_rows_written: int = 0
    oldest_queued_at: datetime | None = None
    attempt_state: ModelHookDrainAttemptState = Field(
        default_factory=ModelHookDrainAttemptState
    )
