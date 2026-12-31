# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The previous delivery event and the number of repairs so far."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_evidence_reading import ModelSourceReading


class ModelHistory(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    source: ModelSourceReading
    previous_event_id: str | None
    previous_state: str | None
    repairs: int | None
