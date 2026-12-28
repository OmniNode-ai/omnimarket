# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One CLAIM and one TERMINAL as the binding of a closing row sees them (OMN-28582), shared by the nodes that bind."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelClaimStart(BaseModel):
    """One CLAIM of a lane, as the binding of a closing row sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    row: int  # its place in the rows read; a later row of the same instant has the higher one
    at: AwareDatetime
    tickets: frozenset[str]
    run: str = ""
    closed: bool = False


class ModelClosingFacts(BaseModel):
    """One TERMINAL, as the binding sees it. ``names`` are its closes-CLAIM=, closes-claim= and closes= values in row order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    lane: str
    tickets: frozenset[str]
    run: str = ""
    names: tuple[str, ...] = ()


__all__ = ["ModelClaimStart", "ModelClosingFacts"]
