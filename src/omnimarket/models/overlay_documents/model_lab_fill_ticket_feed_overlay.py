# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_lab_fill_ticket_feed`` overlay document through (OMN-26762).

The one setting: which ticket service adapter the lab fill reads open launch work through (``linear`` or ``in_memory``).
A set is validated against the whole document, so a non-string is refused with nothing written. No secret lives here.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelLabFillTicketFeedOverlay(BaseModel):
    """The ``node_lab_fill_ticket_feed`` overlay document, as far as a set may touch it."""

    model_config = ConfigDict(frozen=True, extra="allow", strict=True)

    adapter: str = Field(min_length=1)


__all__ = ["ModelLabFillTicketFeedOverlay"]
