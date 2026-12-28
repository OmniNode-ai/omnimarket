# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which rows the work-ledger writer treats as test fixture rows (OMN-28426).

The values are declared in the ``fixture_rows`` section of the writer node's contract;
no default lives in code.
"""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelLedgerFixtureRowPolicy(BaseModel):
    """The declared fixture ticket range and the principals declared as sandboxes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_number_min: int = Field(ge=1)
    ticket_number_max: int = Field(ge=1)
    sandbox_principals: tuple[str, ...]

    @model_validator(mode="after")
    def _range_is_ordered(self) -> Self:
        if self.ticket_number_min > self.ticket_number_max:
            raise ValueError("ticket_number_min exceeds ticket_number_max")
        return self
