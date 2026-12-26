# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``runtime_shutdown_drain`` record through (OMN-27109).

The runtime reads this record when its bus starts and waits, on a stop, for the runs in flight up to
``drain_seconds``. The reader is omnibase_infra's ``ModelShutdownDrainSetting``: it raises on a record it
refuses, so this model accepts nothing that one refuses. The stored number lives only in the store; the
range here is the range the reader accepts.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRuntimeShutdownDrainOverlay(BaseModel):
    """The ``runtime_shutdown_drain`` record: how long a stop waits for runs in flight."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    drain_seconds: float = Field(..., ge=0.0, le=300.0)
