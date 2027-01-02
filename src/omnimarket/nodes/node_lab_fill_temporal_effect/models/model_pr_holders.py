# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which lanes hold each pull request by a live CLAIM (OMN-28580)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ModelPrHoldersRequest(BaseModel):
    """The CLAIMs of the lookback that name a pull request, and what says whether each still holds it."""

    model_config = _FROZEN

    #: The read slots of the lookback in order, and each slot's digest; its ``claims`` are the CLAIMs of any starter,
    #: each a lane, stamp, remote flag and the ``host, run, ticket, pr`` cells.
    starts: tuple[datetime, ...] = ()
    digests: Mapping[datetime, Mapping[str, Any]] = Field(default_factory=dict)
    #: Each lane's newest TERMINAL time.
    ended_at: Mapping[str, datetime] = Field(default_factory=dict)
    #: A CLAIM older than this is past the stored life of a lane.
    alive_since: datetime
    #: The store whose ``document(lane)`` is a claiming lane's stored queue line; None when there is none to read.
    cache: Any = None


class ModelPrHolder(BaseModel):
    """The lanes with a live CLAIM on one pull request: those that write to it, and its second lanes,
    writing or only reading."""

    model_config = _FROZEN

    writers: tuple[str, ...] = ()
    seconds: tuple[str, ...] = ()
    #: Second lanes that only read: they hold another second lane and no line that writes.
    readers: tuple[str, ...] = ()


class ModelPrHolders(BaseModel):
    """``repo#number`` in lower case to its holders; a pull request nobody holds has no entry."""

    model_config = _FROZEN

    holders: Mapping[str, ModelPrHolder] = Field(default_factory=dict)


__all__ = [
    "ModelPrHolder",
    "ModelPrHolders",
    "ModelPrHoldersRequest",
]
