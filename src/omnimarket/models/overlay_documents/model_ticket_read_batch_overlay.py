# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_create_ticket`` overlay document through (OMN-27938).

The one setting: how many tickets a read_batch reads at once. An absent value keeps the contract's value.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class ModelTicketReadBatchOverlay(BaseModel):
    """The ``node_create_ticket`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_batch_max_concurrent_reads: StrictInt | None = Field(default=None, ge=1)


__all__ = ["ModelTicketReadBatchOverlay"]
