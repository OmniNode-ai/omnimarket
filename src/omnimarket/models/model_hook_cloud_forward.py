# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed shapes of the lab hook forwarder (OMN-27000 phase 2)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.hook_source.model_hook_source import (
    ModelSourceRead,
    ModelSourceRecord,
)
from omnimarket.models.hook_source.protocol_hook_source import ProtocolHookSource


class ModelHookCloudForwardOutcome(BaseModel):
    """One forwarder tick: what it read, kept, released, pruned and sent, and the door's last answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: str
    state: str
    read: int = 0
    kept: int = 0
    unreadable: int = 0
    released: int = 0
    pruned: int = 0
    held: int = 0
    sent: int = 0
    parked: int = 0
    outbox: int = 0
    lag: int = 0
    status: int | None = None
    detail: str = ""
    sent_keys: tuple[str, ...] = ()
    requeued: int = 0
    posts: int = 0
    post_seconds_total: float = 0.0
    post_seconds_max: float = 0.0
    phase_seconds: dict[str, float] = Field(default_factory=dict)


__all__ = [
    "ModelHookCloudForwardOutcome",
    "ModelSourceRead",
    "ModelSourceRecord",
    "ProtocolHookSource",
]
