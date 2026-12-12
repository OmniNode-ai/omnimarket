# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One drain cycle: the policy, the previous attempt state and the instant the cycle runs at."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.nodes.node_hook_emit_drain_effect.models.model_hook_drain_attempt_state import (
    ModelHookDrainAttemptState,
)
from omnimarket.nodes.node_hook_emit_drain_effect.models.model_hook_drain_policy import (
    ModelHookDrainPolicy,
)


class ModelHookDrainRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    policy: ModelHookDrainPolicy
    attempt_state: ModelHookDrainAttemptState = Field(
        default_factory=ModelHookDrainAttemptState
    )
    now: Annotated[datetime, AwareDatetime]
