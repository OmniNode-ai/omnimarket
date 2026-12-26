# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How long a finished ticket with unchanged text is not sent again (overlay ``lane_queue_no_resend``, OMN-23376)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelNoResendSettings(BaseModel):
    """The ``lane_queue_no_resend`` record; the node contract holds the value used while the store holds none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Hours after an end row in which the queue does not send its ticket again; 720 is the ledger read's own reach.
    hold_hours: float = Field(gt=0, le=720)


__all__ = ["ModelNoResendSettings"]
