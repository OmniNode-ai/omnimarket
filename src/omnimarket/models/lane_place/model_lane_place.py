# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One request against the places of one host or the waiting entry of one lane, and its answer (OMN-28003)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class EnumLanePlaceOperation(StrEnum):
    """``read`` counts the room left, ``take`` leases one place, ``release`` gives it back. ``wait`` records that a
    lane waits on one launching host, ``waiting`` names another launching host where it waits, ``clear`` removes this
    launching host's entry."""

    READ = "read"
    TAKE = "take"
    RELEASE = "release"
    WAIT = "wait"
    WAITING = "waiting"
    CLEAR = "clear"


_WAITING_OPERATIONS = frozenset(
    {
        EnumLanePlaceOperation.WAIT,
        EnumLanePlaceOperation.WAITING,
        EnumLanePlaceOperation.CLEAR,
    }
)


class ModelLanePlaceRequest(BaseModel):
    """A host, the lease holder and what the launcher's reading of that host showed; or a lane and the launching host
    that asks about its waiting entry."""

    model_config = _FROZEN

    operation: EnumLanePlaceOperation
    #: The lab host of a place operation.
    host: str = ""
    #: The lane name and the launching host of a waiting operation.
    lane: str = ""
    launcher: str = ""
    #: Names one start. Required by ``take`` and ``release``.
    holder: str = ""
    #: The free places the reading showed (``lane_slots``), its cap (0: none declared) and its placed count.
    slots: int = 0
    cap: int = 0
    placed: int = Field(default=0, ge=0)
    #: How long a taken lease or a waiting entry stands if it is never given back. Required by ``take`` and ``wait``.
    lease_seconds: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _names_its_subject(self) -> ModelLanePlaceRequest:
        if self.operation in _WAITING_OPERATIONS:
            if not (self.lane and self.launcher):
                raise ValueError(f"{self.operation} needs lane and launcher")
        elif not self.host:
            raise ValueError(f"{self.operation} needs host")
        return self


class ModelLanePlaceResult(BaseModel):
    """The places still free for a new start, and whether this request's lease or waiting entry is held."""

    model_config = _FROZEN

    host: str = ""
    room: int = Field(default=0, ge=0)
    taken: bool = False
    #: The other launching host on which the lane of a waiting operation waits; empty when there is none.
    waiting_on: str = ""
    #: Why the store could not be read or written; empty when it answered. A request with a reason takes nothing.
    unreadable: str = ""


__all__ = ["EnumLanePlaceOperation", "ModelLanePlaceRequest", "ModelLanePlaceResult"]
