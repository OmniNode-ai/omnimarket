# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_umbrella_ticket_compute`` overlay document through (OMN-26962).

The one setting: the umbrella ticket ids whose PRs and lanes carry no evidence of their own. A set is validated against
the whole document, so an empty list or a value that is not a ticket id is refused with nothing written. The overlay file
that bootstraps a host while the store holds no record spells the same value as one comma-separated string; both read here.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

_TICKET_ID = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")


class ModelUmbrellaTicketOverlay(BaseModel):
    """The ``node_umbrella_ticket_compute`` overlay document: a non-empty list of ticket ids."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    umbrella_tickets: tuple[str, ...] = Field(min_length=1)

    @field_validator("umbrella_tickets", mode="before")
    @classmethod
    def _split_file_spelling(cls, value: Any) -> Any:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(","))
        return value

    @field_validator("umbrella_tickets")
    @classmethod
    def _ticket_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(_TICKET_ID.fullmatch(ticket) is None for ticket in value):
            raise ValueError("every umbrella ticket is a ticket id such as OMN-123")
        return value


__all__ = ["ModelUmbrellaTicketOverlay"]
