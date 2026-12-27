# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_create_ticket`` overlay document through (OMN-27938).

How many tickets a read_batch reads at once, where an absent value keeps the contract's value; the oldest kept
copy of a ticket a read may be answered with, where an absent value answers none; and the page and time limits
of a complete read, where an absent value refuses the complete read (OMN-28623).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictInt


class ModelTicketReadBatchOverlay(BaseModel):
    """The ``node_create_ticket`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_batch_max_concurrent_reads: StrictInt | None = Field(default=None, ge=1)
    read_copy_max_age_ceiling_s: StrictInt | None = Field(default=None, ge=1)
    complete_read_max_pages: StrictInt | None = Field(default=None, ge=1)
    complete_read_timeout_s: StrictInt | None = Field(default=None, ge=1)


__all__ = ["ModelTicketReadBatchOverlay"]
