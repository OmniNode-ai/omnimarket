# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the lanes' STATUS rows say about the starts that were refused: the request and the result (OMN-26673)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelRefusedStartsRequest(BaseModel):
    """STATUS and TERMINAL rows as (lane, stamp, row text), and what tells the host lane cap's refusal apart."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[tuple[str, str, str], ...]
    #: Each lane's newest CLAIM.
    claim_at: dict[str, datetime] = Field(default_factory=dict)
    #: The ``exit`` cell and the typed code of a start the host lane cap refused; empty, no row is read as one.
    refusal_exit: str = ""
    refusal_code: str = ""


class ModelRefusedStarts(BaseModel):
    """The rows worth keeping, and the lanes whose start a host refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Each lane's newest STATUS row, newest exit-75 one and newest TERMINAL of a start turned away, cut to the cells that are read; the request takes them again.
    kept: tuple[tuple[str, str, str], ...] = ()
    #: For a lane a host refused: the stamp and status of the refusal, the cap's typed code for the cap's.
    host_state: dict[str, tuple[datetime, str]] = Field(default_factory=dict)
    #: Lanes whose start the cap or a host's guard turned away, with no later CLAIM: their CLAIM is no lane.
    unclaimed: frozenset[str] = frozenset()
