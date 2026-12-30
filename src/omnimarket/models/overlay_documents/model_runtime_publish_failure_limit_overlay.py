# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``runtime_publish_failure_limit`` record through (OMN-28283).

The event bus reads this record to decide how many failed sends in a row on one topic mark publishing as degraded.
The reader is omnibase_infra's ``ModelPublishFailureLimitSetting``, which takes a whole number of at least one, so
this model accepts nothing that one refuses. With no record stored the reader keeps its own default.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelRuntimePublishFailureLimitOverlay(BaseModel):
    """The ``runtime_publish_failure_limit`` record: failed sends in a row that degrade the bus."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    degraded_after: int = Field(..., ge=1)
