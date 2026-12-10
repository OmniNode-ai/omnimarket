# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ask done check request, shared by the node that runs the checks and the node that schedules them."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

# A done check names what it reads: ``floor:piece=6,status=working`` reads the floor, and
# ``row:lane=host-reading,probe=ledger-durability,verdict=WORKING`` reads the ledger for a row
# with those cells stamped after the ask. No space and no pipe, so it is one ledger cell.
_SPEC = r"^(floor|row):[A-Za-z0-9_.-]+=[A-Za-z0-9_.:-]+(,[A-Za-z0-9_.-]+=[A-Za-z0-9_.:-]+)*$"


class ModelAskToCheck(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ask_id: str = Field(pattern=r"^ask-[0-9a-f]{10}$")
    said_at: AwareDatetime
    done_check: str = Field(pattern=_SPEC)


class ModelAskDoneCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    asks: tuple[ModelAskToCheck, ...] = Field(min_length=1)
    write: bool


__all__ = ["ModelAskDoneCheckRequest", "ModelAskToCheck"]
