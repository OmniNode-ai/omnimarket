# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed shapes of one drain cycle of the hook cloud sender (OMN-27000)."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class EnumHookCloudSendState(StrEnum):
    """What one drain cycle did."""

    IDLE = "idle"  # the spool held nothing
    SENT = "sent"  # the door took the whole batch (202)
    PARTIAL = "partial"  # the door took part of it; the rest stays spooled
    RETRY = "retry"  # nothing confirmed; every record stays spooled
    HELD = "held"  # the route sends nothing (off, or via-lab with no door named for the spooled residue)
    UNKNOWN_MACHINE = "unknown-machine"  # the record names no entry for this machine; every record is kept


class ModelIngestReply(BaseModel):
    """The door's answer to one batch: its status code and JSON body (empty when it sent none)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: int
    body: dict[str, object] = Field(default_factory=dict)


class ModelHookCloudSendOutcome(BaseModel):
    """One drain cycle: what was sent, parked and kept, and the door's status."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumHookCloudSendState
    sent: int = 0
    parked: int = 0
    kept: int = 0
    status: int | None = None
    detail: str = ""
    sent_keys: tuple[str, ...] = ()


class ProtocolIngestTransport(Protocol):
    """Posts one batch body to the door. Raises ``OSError`` (any subclass) when no answer came."""

    def post(
        self, url: str, token: str, body: bytes, timeout_s: float
    ) -> ModelIngestReply:
        """Post the body to the url under the token; raise OSError when no answer came."""


class ProtocolIngestToken(Protocol):
    """The door token a reference names. ``invalidate`` drops a cached value the door refused."""

    def token(self, token_ref: str) -> str:
        """Return the token value the reference names."""

    def invalidate(self) -> None:
        """Drop the cached token."""


__all__ = [
    "EnumHookCloudSendState",
    "ModelHookCloudSendOutcome",
    "ModelIngestReply",
    "ProtocolIngestToken",
    "ProtocolIngestTransport",
]
