# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""An answer that arrived after its run was over budget (OMN-28167)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ModelDelegationLateAnswer(BaseModel):
    """The kept answer, read back by the run's correlation id."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    delivery_id: UUID
    tenant_id: str | None
    task_type: str
    content: str
    model_used: str
    latency_ms: int | None
    received_at: datetime
    #: The status of the run's one terminal; "open" while it has none yet.
    run_status: str = "open"


__all__ = ["ModelDelegationLateAnswer"]
