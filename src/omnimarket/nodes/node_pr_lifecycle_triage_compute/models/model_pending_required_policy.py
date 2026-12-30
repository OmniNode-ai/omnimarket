# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pending-required policy the node's packaged contract declares."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, Json


class ModelPendingRequiredPolicy(BaseModel):
    """The contract's ``pending_required`` block: how long a context may hold, and for each summary check a
    pattern of the checks it waits for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bound_minutes: float = Field(..., gt=0)
    summed_checks: Json[dict[str, str]]


__all__: list[str] = ["ModelPendingRequiredPolicy"]
