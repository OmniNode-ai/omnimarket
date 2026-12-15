# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ticket hand-edit alarm's settings through (OMN-23776).

Every key is optional: a key the store does not hold takes the node's contract default (``settings_defaults``). No value
is a secret.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class ModelTicketHandEditAlarmOverlay(BaseModel):
    """The alarm's operational settings, as the settings store holds them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    check_interval_seconds: PositiveInt | None = None
    initial_lookback_seconds: PositiveInt | None = None
    max_pages: PositiveInt | None = None
    node_actor_id: str | None = Field(default=None, min_length=1)


__all__: list[str] = ["ModelTicketHandEditAlarmOverlay"]
