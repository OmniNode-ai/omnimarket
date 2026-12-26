# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``host_write_history`` overlay document through (OMN-28167).

The reading interval and the slow synced write limit of the host write recorder. Neither has a value in code or in a
contract: with one absent the recorder refuses to start. Both are optional here so that each can be set by itself.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class ModelHostWriteHistoryOverlay(BaseModel):
    """The ``host_write_history`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Seconds between two readings of the per unit write counters.
    interval_seconds: StrictInt | None = Field(default=None, ge=1)
    #: A synced write slower than this many milliseconds is recorded.
    slow_sync_ms: StrictInt | None = Field(default=None, ge=1)


__all__ = ["ModelHostWriteHistoryOverlay"]
