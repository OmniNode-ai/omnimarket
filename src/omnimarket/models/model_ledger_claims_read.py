# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The duplicate guard's claims read, as its snapshot contract declares it (OMN-26433)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["ModelLedgerClaimsReadConfig"]


class ModelLedgerClaimsReadConfig(BaseModel):
    """What the guard reads through the ledger reader node, and how long each read may wait.

    The read is one ``open-claims`` point read of the ledger reader (OMN-26387): the CLAIMs opened inside ``window_hours`` that no
    later TERMINAL or RELEASE closed, each with the newest row of its lane. The point query is answered from the state table, not
    from the shared window-read queue that ``rows`` reads wait in, so a backed-up window queue does not stall the guard. A read that
    fails is asked once more, the same read, with ``retry_timeout_s``: no every-row read is ever a fallback. A first read waits at
    most ``primary_timeout_s``, and every read of the guard together never waits more than ``total_budget_s``. When a read and its
    retry both fail the guard is unchecked.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    window_hours: int = Field(ge=1, le=24 * 30)
    primary_timeout_s: float = Field(gt=0)
    retry_timeout_s: float = Field(gt=0)
    total_budget_s: float = Field(gt=0)

    @model_validator(mode="after")
    def _tiers_fit_the_budget(self) -> ModelLedgerClaimsReadConfig:
        if self.primary_timeout_s + self.retry_timeout_s > self.total_budget_s:
            raise ValueError(
                "the waits of the read and of its retry must fit total_budget_s"
            )
        return self
