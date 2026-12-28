# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live read replay gate's shapes and verdict (OMN-28116). No model here holds row content."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    EnumWorkLedgerQueryKind,
)


class ModelWorkLedgerLiveReadShape(BaseModel):
    """One read a live caller sent: who, what kind, how long a window, and its request flags."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: str = Field(min_length=1)
    kind: EnumWorkLedgerQueryKind
    window_s: int | None = Field(default=None, ge=0)
    scope: Literal["none", "lane", "lanes", "ticket", "pr"] = "none"
    full: bool = False
    paged: bool = False


class ModelWorkLedgerLiveReadShapes(BaseModel):
    """The shapes read from the counting lines, and how many counted reads could not be read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    shapes: tuple[ModelWorkLedgerLiveReadShape, ...] = ()
    unreadable: int = Field(default=0, ge=0)


class ModelWorkLedgerReplayRequest(BaseModel):
    """The counting lines of the last hours, and the instant the windows are counted back from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[str, ...]
    now: AwareDatetime


class ModelWorkLedgerNewRefusal(BaseModel):
    """A read the running runtime answers and the proposed one does not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reader: str
    window_s: int | None
    kind: EnumWorkLedgerQueryKind
    code: str


class ModelWorkLedgerReplayVerdict(BaseModel):
    """``passed`` False stops the proposal; ``reason`` names each reader and window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    passed: bool
    reason: str
    replayed: int = Field(ge=0)
    unreadable: int = Field(ge=0)
    new_refusals: tuple[ModelWorkLedgerNewRefusal, ...] = ()


__all__ = [
    "ModelWorkLedgerLiveReadShape",
    "ModelWorkLedgerLiveReadShapes",
    "ModelWorkLedgerNewRefusal",
    "ModelWorkLedgerReplayRequest",
    "ModelWorkLedgerReplayVerdict",
]
