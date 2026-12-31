# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One request against the places of one host, and its answer (OMN-28003)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class EnumLanePlaceOperation(StrEnum):
    """``read`` counts the room left, ``take`` leases one place, ``release`` gives it back."""

    READ = "read"
    TAKE = "take"
    RELEASE = "release"


class ModelLanePlaceRequest(BaseModel):
    """A host, the lease holder and what the launcher's reading of that host showed."""

    model_config = _FROZEN

    operation: EnumLanePlaceOperation
    host: str = Field(min_length=1)
    #: Names one start. Required by ``take`` and ``release``.
    holder: str = ""
    #: The free places the reading showed (``lane_slots``), its cap (0: none declared) and its placed count.
    slots: int = 0
    cap: int = 0
    placed: int = Field(default=0, ge=0)
    #: How long a taken lease stands if it is never given back. Required by ``take``.
    lease_seconds: int = Field(default=0, ge=0)


class ModelLanePlaceResult(BaseModel):
    """The places still free for a new start, and whether this request's lease is held."""

    model_config = _FROZEN

    host: str
    room: int = Field(ge=0)
    taken: bool = False
    #: Why the store could not be read or written; empty when it answered. A request with a reason takes nothing.
    unreadable: str = ""


__all__ = ["EnumLanePlaceOperation", "ModelLanePlaceRequest", "ModelLanePlaceResult"]
