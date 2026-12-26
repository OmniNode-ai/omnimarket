# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed models of the lane verdict close (OMN-27913)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field


class ModelLivePr(BaseModel):
    """One live read of a pull request: its state, head and net diff counts (None when unread)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: str
    head: str
    title: str = ""
    author_is_bot: bool = False
    additions: int | None = None
    deletions: int | None = None
    changed_files: int | None = None


class ModelLaneVerdictCloseCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    since: datetime
    #: False reads and judges but writes nothing: no claim, comment, close or row.
    write: bool = True


class ModelLaneVerdictCloseResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str = "completed"
    closed: tuple[str, ...] = ()
    refused: tuple[tuple[str, str], ...] = ()
    already_closed: tuple[str, ...] = ()
    #: A TERMINAL not acted on: no pr= on its lane's CLAIM, or already judged at its head.
    skipped: tuple[str, ...] = ()
    #: Judged close but left alone because write was False.
    would_close: tuple[str, ...] = ()
    error: str = ""


class ProtocolPrScm(Protocol):
    """The live pull request reads and the three writes the node makes. A ref is OmniNode-ai/<repo>#<n>."""

    def read_pr(self, ref: str) -> ModelLivePr | None: ...

    def read_state(self, ref: str) -> str | None: ...

    def claim(self, ref: str) -> bool: ...

    def comment(self, ref: str, body: str) -> bool: ...

    def close(self, ref: str) -> bool: ...


class ProtocolServiceResolver(Protocol):
    """The slice of the ONEX container the handler resolves its ports from."""

    def get_service(
        self, protocol_type: Any, service_name: str | None = None
    ) -> Any: ...


class ProtocolLaneVerdictCloseSettings(Protocol):
    """The lane the STATUS rows are written under, and the clock."""

    @property
    def lane(self) -> str: ...

    def now(self) -> datetime: ...
