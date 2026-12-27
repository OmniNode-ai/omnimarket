# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``runtime_consumer_idle_bound`` record through (OMN-19355).

The event bus reads this record once per bus at boot and restarts a listener with no record in dispatch that
has not polled for longer than ``idle_seconds``. The reader is omnibase_infra's
``ModelConsumerIdleBoundSetting``: it raises on a record it refuses, so this model accepts nothing that one
refuses. The stored number lives only in the store.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRuntimeConsumerIdleBoundOverlay(BaseModel):
    """The ``runtime_consumer_idle_bound`` record: how long an idle listener may go without a poll."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    idle_seconds: float = Field(..., gt=0.0)
