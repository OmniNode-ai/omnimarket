# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``host_io_stall_alarm`` overlay document through (OMN-28174).

The limit and the hold time of the disk full stall alarm. Neither has a value in code or in a contract: an absent
one is reported by its own alarm. Both are optional here so that each can be set by itself.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt


class ModelHostIoStallAlarmOverlay(BaseModel):
    """The ``host_io_stall_alarm`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Share of time, in percent, during which every task of a host was stalled on IO.
    limit_percent: StrictInt | StrictFloat | None = Field(default=None, gt=0, lt=100)
    #: How long the stall must stay above the limit (and, to recover, at or below it).
    hold_seconds: StrictInt | None = Field(default=None, ge=1)


__all__ = ["ModelHostIoStallAlarmOverlay"]
