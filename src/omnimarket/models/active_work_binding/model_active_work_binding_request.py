# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The parsed rows plus the three inputs the caller reads and passes in."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.active_work_binding.model_active_work_row import (
    ModelActiveWorkRow,
)


class ModelActiveWorkBindingRequest(BaseModel):
    """``claim_lines`` are the queue line names with an open CLAIM, ``open_prs`` are
    ``repo#number`` of pull requests that are open, ``ticket_criteria`` maps a ticket id
    to the text of its acceptance criteria.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelActiveWorkRow, ...]
    claim_lines: frozenset[str] = frozenset()
    open_prs: frozenset[str] = frozenset()
    ticket_criteria: dict[str, str] = Field(default_factory=dict)
