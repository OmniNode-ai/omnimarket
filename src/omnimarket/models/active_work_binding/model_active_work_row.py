# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One parsed row of the orchestrator's active-work tracker table."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelActiveWorkRow(BaseModel):
    """The cells the binding check reads; the other tracker cells are not carried."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row_id: str
    state: str
    tickets: str
    next_step: str
    # The pull request cell, as written.
    pr: str = ""
    # The owner cell, as written ("" when the table has none).
    owner: str = ""
